"""Manager 실행, 자동 종료 감시 및 Uvicorn 수명주기 관리."""

import asyncio
import os
from pathlib import Path
import signal
import socket
import threading
import time
import webbrowser
from contextlib import ExitStack
from types import FrameType

import fastapi
import uvicorn

from core import naify_image_fetcher
from core.naify_file_io import write_bytes_atomically
from core.naify_logger import print_log

MANAGER_HOST = "127.0.0.1"
MANAGER_PORT = 8000
COMPACT_PORT = 80
MANAGER_ORIGIN = f"http://{MANAGER_HOST}:{MANAGER_PORT}"
MANAGER_DISCONNECT_GRACE = 1.0
MANAGER_WATCH_INTERVAL = 0.5
COMPACT_RETRY_INTERVAL = 3.0


def open_manager() -> None:
    """기본 브라우저에서 Manager 열기."""
    if os.environ.get("NAIFY_NO_BROWSER") != "1":
        webbrowser.open(f"{MANAGER_ORIGIN}/")


def shutdown_server(app: fastapi.FastAPI, server: uvicorn.Server) -> None:
    """활성 요청과 생성 대기열 처리를 완료한 뒤 서버 종료."""
    with app.state.request_condition:
        app.state.request_condition.wait_for(
            lambda: app.state.active_requests == 0
        )

    queue = naify_image_fetcher.generation_request_queue
    worker = app.state.generation_worker
    with queue.all_tasks_done:
        # Worker 비정상 종료에 따른 무한 대기 방지.
        while queue.unfinished_tasks and worker.is_alive():
            queue.all_tasks_done.wait(timeout=1.0)

        worker_failed = bool(queue.unfinished_tasks)

    if worker_failed:
        print_log(content="Shutdown | worker stopped with pending tasks")
    else:
        print_log(content="Shutdown | all requests completed")

    server.should_exit = True


def begin_shutdown(app: fastapi.FastAPI, reason: str) -> bool:
    """중복 종료 요청 차단 및 안전 종료 스레드 시작."""
    with app.state.request_condition:
        if app.state.shutting_down:
            started = False
            return started

        app.state.shutting_down = True

    print_log(content=reason)
    threading.Thread(
        target=shutdown_server,
        args=(app, app.state.uvicorn_server),
        daemon=True
    ).start()
    started = True

    return started


async def watch_manager(app: fastapi.FastAPI) -> None:
    """마지막 SSE 연결 종료 후 유예 시간 경과 시 자동 종료."""
    while not app.state.shutting_down:
        await asyncio.sleep(MANAGER_WATCH_INTERVAL)
        disconnected_at = app.state.manager_disconnected_at

        if (
            app.state.manager_connections == 0
            and disconnected_at is not None
            and time.monotonic() - disconnected_at >= MANAGER_DISCONNECT_GRACE
        ):
            if begin_shutdown(app, "Shutdown | Manager disconnected"):
                return


class NaifyServer(uvicorn.Server):
    """터미널 종료 신호와 Naify 안전 종료 경로의 연결."""

    def __init__(self, config: uvicorn.Config, app: fastapi.FastAPI) -> None:
        """Uvicorn 서버 및 종료 신호 상태 초기화."""
        super().__init__(config)
        self.app = app
        self.shutdown_signal: int | None = None
        self.shutdown_signal_handled = False
        self.compact_retry_at = 0.0
        self.startup_ready_written = False

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        """최초 종료 신호 기록 및 반복 Ctrl+C의 즉시 종료."""
        if self.shutdown_signal is not None and sig == signal.SIGINT:
            # 강제 종료 시 잠금 대기 및 기존 로그 처리 우회.
            try:
                os.write(2, b"\nNaify | Forced shutdown (Ctrl+C)\n")
            finally:
                os._exit(130)

        if self.shutdown_signal is None:
            self.shutdown_signal = sig

    async def retry_compact_port(self) -> None:
        """실행 중 80번 포트 복구 및 기존 ASGI 수명주기 공유."""
        if self.app.state.compact_available or self.app.state.shutting_down:
            return
        now = time.monotonic()
        if now < self.compact_retry_at:
            return
        self.compact_retry_at = now + COMPACT_RETRY_INTERVAL
        compact_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                compact_socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            compact_socket.bind((MANAGER_HOST, COMPACT_PORT))
            def protocol_factory():
                return self.config.http_protocol_class(
                    config=self.config, server_state=self.server_state,
                    app_state=self.lifespan.state
                )
            server = await asyncio.get_running_loop().create_server(
                protocol_factory, sock=compact_socket, backlog=self.config.backlog
            )
        except OSError as exc:
            compact_socket.close()
            self.app.state.compact_error = getattr(exc, "winerror", None) or exc.errno
            return
        except BaseException:
            compact_socket.close()
            raise
        self.servers.append(server)
        self.app.state.compact_available = True
        self.app.state.compact_error = None
        print_log(content="Port 80 recovered")

    async def on_tick(self, counter: int) -> bool:
        """서버 초기화 이후 이벤트 루프에서 안전 종료 요청 처리."""
        if self.shutdown_signal is not None and not self.shutdown_signal_handled:
            self.shutdown_signal_handled = True
            if self.shutdown_signal == signal.SIGINT:
                reason = "Shutdown | Ctrl+C"
            else:
                reason = "Shutdown | SIGTERM"

            # 신호 처리기 내부의 잠금 접근 방지 및 기존 종료 경로 재사용.
            begin_shutdown(self.app, reason)

        if getattr(self, "started", False) and not self.app.state.shutting_down and self.shutdown_signal is None:
            await self.retry_compact_port()
            ready_path = os.environ.get("NAIFY_UPDATE_STARTUP_READY")
            if ready_path and not self.startup_ready_written:
                write_bytes_atomically(Path(ready_path), b"ready")
                self.startup_ready_written = True
                os.environ.pop("NAIFY_UPDATE_STARTUP_READY", None)

        should_exit = await super().on_tick(counter)

        return should_exit


def run_server(app: fastapi.FastAPI) -> None:
    """80번 및 8000번 포트를 하나의 ASGI 서버로 실행."""
    uvicorn_config = uvicorn.Config(
        app,
        host=MANAGER_HOST,
        port=MANAGER_PORT,
        reload=False,
        access_log=False,
        use_colors=False
    )
    uvicorn_server = NaifyServer(uvicorn_config, app)
    app.state.uvicorn_server = uvicorn_server
    app.state.compact_available = False
    app.state.compact_error = None

    with ExitStack() as stack:
        legacy_socket = uvicorn_config.bind_socket()
        stack.callback(legacy_socket.close)
        sockets = [legacy_socket]

        compact_socket = stack.enter_context(
            socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        )
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                compact_socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            compact_socket.bind((MANAGER_HOST, COMPACT_PORT))
            sockets.append(compact_socket)
            app.state.compact_available = True
        except OSError as exc:
            app.state.compact_error = getattr(exc, "winerror", None) or exc.errno
            print_log(content=f"Port 80 unavailable | using 8000 | {exc}")

        # 두 포트의 Worker, 대기열, 캐시 및 수명주기 공유.
        uvicorn_server.run(sockets=sockets)
