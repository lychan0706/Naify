"""Manager 실행, 자동 종료 감시 및 Uvicorn 수명주기 관리."""

import asyncio
import socket
import threading
import time
import webbrowser
from contextlib import ExitStack

import fastapi
import uvicorn

from core import naify_image_fetcher
from core.naify_logger import print_log

MANAGER_HOST = "127.0.0.1"
MANAGER_PORT = 8000
COMPACT_PORT = 80
MANAGER_ORIGIN = f"http://{MANAGER_HOST}:{MANAGER_PORT}"
MANAGER_DISCONNECT_GRACE = 1.0
MANAGER_WATCH_INTERVAL = 0.5


def open_manager() -> None:
    """기본 브라우저에서 Manager 열기."""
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
    uvicorn_server = uvicorn.Server(uvicorn_config)
    app.state.uvicorn_server = uvicorn_server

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
        except OSError as exc:
            print_log(content=f"Port 80 unavailable | using 8000 | {exc}")

        # 두 포트의 Worker, 대기열, 캐시 및 수명주기 공유.
        uvicorn_server.run(sockets=sockets)
