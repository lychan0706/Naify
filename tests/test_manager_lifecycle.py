"""Manager 자동 종료, 재연결 및 대기열 상태 검증."""

import asyncio
import signal
import threading
import time
import unittest
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import uvicorn
import main

from core import naify_image_fetcher, naify_server
from core.naify_config import NaifyConfig, NaifySecrets


class ManagerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_close_beacon_only_retires_its_current_stream(self) -> None:
        first, second = uuid4(), uuid4()
        old, current, other = object(), object(), object()
        state = SimpleNamespace(manager_streams={first: current, second: other}, manager_disconnected_at=None)
        app = SimpleNamespace(state=state)
        request = SimpleNamespace(app=app, headers={"origin": main.MANAGER_ORIGIN})
        main.disconnect_manager(app, first, old)
        self.assertIs(state.manager_streams[first], current)
        await main.manager_closed(request, first)
        self.assertEqual(state.manager_streams, {second: other})
        self.assertIsNone(state.manager_disconnected_at)
        await main.manager_closed(request, second)
        last_close = state.manager_disconnected_at
        self.assertIsNotNone(last_close)
        main.disconnect_manager(app, second, other)
        self.assertEqual(state.manager_disconnected_at, last_close)

    async def test_last_connection_triggers_shutdown(self) -> None:
        app = SimpleNamespace(state=SimpleNamespace(
            shutting_down=False, manager_streams={},
            manager_disconnected_at=time.monotonic() - 2.0
        ))
        with patch.object(naify_server, "MANAGER_WATCH_INTERVAL", 0.001), \
                patch.object(naify_server, "begin_shutdown", return_value=True) as shutdown:
            await asyncio.wait_for(naify_server.watch_manager(app), timeout=1.0)
        shutdown.assert_called_once_with(app, "Shutdown | Manager disconnected")

    async def test_reconnected_manager_keeps_server_running(self) -> None:
        app = SimpleNamespace(state=SimpleNamespace(
            shutting_down=False, manager_streams={'tab': object()},
            manager_disconnected_at=None
        ))
        with patch.object(naify_server, "MANAGER_WATCH_INTERVAL", 0.001), \
                patch.object(naify_server, "begin_shutdown") as shutdown:
            task = asyncio.create_task(naify_server.watch_manager(app))
            try:
                await asyncio.sleep(0.02)
                shutdown.assert_not_called()
            finally:
                app.state.shutting_down = True
                await asyncio.wait_for(task, timeout=1.0)

    async def test_never_connected_manager_does_not_trigger_shutdown(self) -> None:
        app = SimpleNamespace(state=SimpleNamespace(
            shutting_down=False, manager_streams={},
            manager_disconnected_at=None
        ))
        with patch.object(naify_server, "MANAGER_WATCH_INTERVAL", 0.001), \
                patch.object(naify_server, "begin_shutdown") as shutdown:
            task = asyncio.create_task(naify_server.watch_manager(app))
            try:
                await asyncio.sleep(0.02)
                shutdown.assert_not_called()
            finally:
                app.state.shutting_down = True
                await asyncio.wait_for(task, timeout=1.0)


class ServerShutdownTests(unittest.TestCase):
    def test_shutdown_waits_for_active_requests(self) -> None:
        state = SimpleNamespace(
            active_requests=1,
            request_condition=threading.Condition(),
            generation_worker=SimpleNamespace(is_alive=lambda: True)
        )
        app = SimpleNamespace(state=state)
        server = SimpleNamespace(should_exit=False)
        queue = Queue()

        with patch.object(naify_image_fetcher, "generation_request_queue", queue):
            worker = threading.Thread(target=naify_server.shutdown_server, args=(app, server))
            worker.start()
            try:
                self.assertFalse(server.should_exit)
                with state.request_condition:
                    state.active_requests = 0
                    state.request_condition.notify_all()
            finally:
                worker.join(timeout=1.0)

        self.assertFalse(worker.is_alive())
        self.assertTrue(server.should_exit)

    def test_port_80_failure_preserves_port_8000(self) -> None:
        app = SimpleNamespace(state=SimpleNamespace())
        legacy_socket = MagicMock()
        compact_socket = MagicMock()
        compact_socket.__enter__.return_value = compact_socket
        compact_socket.bind.side_effect = OSError("port unavailable")

        with patch.object(naify_server.uvicorn, "Config") as config, \
                patch.object(naify_server, "NaifyServer") as server, \
                patch.object(naify_server.socket, "socket", return_value=compact_socket):
            config.return_value.bind_socket.return_value = legacy_socket
            naify_server.run_server(app)

        server.return_value.run.assert_called_once_with(sockets=[legacy_socket])
        self.assertFalse(app.state.compact_available)


class TerminalSignalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.app = SimpleNamespace(state=SimpleNamespace(shutting_down=False))
        config = uvicorn.Config(lambda scope, receive, send: None)
        self.server = naify_server.NaifyServer(config, self.app)

    async def test_first_ctrl_c_uses_existing_shutdown_path(self) -> None:
        with patch.object(naify_server, "begin_shutdown", return_value=True) as shutdown, \
                patch.object(uvicorn.Server, "on_tick", new_callable=AsyncMock) as tick:
            tick.return_value = False

            # 초기화 중 신호 수신 시 즉시 종료하지 않고 첫 서버 Tick까지 보류.
            self.server.handle_exit(signal.SIGINT, None)
            shutdown.assert_not_called()
            self.assertFalse(self.server.should_exit)

            await self.server.on_tick(0)
            await self.server.on_tick(1)

        shutdown.assert_called_once_with(self.app, "Shutdown | Ctrl+C")

    async def test_sigterm_uses_existing_shutdown_path(self) -> None:
        with patch.object(naify_server, "begin_shutdown", return_value=True) as shutdown, \
                patch.object(uvicorn.Server, "on_tick", new_callable=AsyncMock) as tick:
            tick.return_value = False
            self.server.handle_exit(signal.SIGTERM, None)
            await self.server.on_tick(0)

        shutdown.assert_called_once_with(self.app, "Shutdown | SIGTERM")

    async def test_compact_port_recovers_on_same_server(self) -> None:
        self.app.state.compact_available = False
        self.app.state.compact_error = 10048
        self.server.servers = []
        listener = MagicMock()
        sock = MagicMock()
        with patch.object(naify_server.socket, "socket", return_value=sock), \
                patch.object(asyncio.get_running_loop(), "create_server", new_callable=AsyncMock, return_value=listener):
            await self.server.retry_compact_port()
        self.assertTrue(self.app.state.compact_available)
        self.assertIsNone(self.app.state.compact_error)
        self.assertEqual(self.server.servers, [listener])

    async def test_second_ctrl_c_forces_exit(self) -> None:
        self.server.handle_exit(signal.SIGINT, None)
        with patch.object(naify_server.os, "write"), \
                patch.object(naify_server.os, "_exit", side_effect=SystemExit(130)) as force_exit:
            with self.assertRaises(SystemExit):
                self.server.handle_exit(signal.SIGINT, None)

        force_exit.assert_called_once_with(130)


class QueueSnapshotTests(unittest.TestCase):
    def test_snapshot_uses_actual_queue_and_not_log_text(self) -> None:
        queue = Queue()
        for image_id in ("first", "second"):
            queue.put(naify_image_fetcher.GenerationRequest(
                image_id, NaifySecrets(), NaifyConfig(), "prompt"
            ))
        active = {"id": "active", "started_at": 100.0, "progress": 75}
        with patch.object(naify_image_fetcher, "generation_request_queue", queue), \
                patch.object(naify_image_fetcher, "active_generation", active), \
                patch.object(naify_image_fetcher, "cache_revision", 3):
            snapshot = naify_image_fetcher.get_queue_snapshot()

        self.assertEqual(snapshot["active"], active)
        self.assertEqual(snapshot["waiting"], ["first", "second"])
        self.assertEqual(snapshot["count"], 2)
        self.assertEqual(snapshot["cache_revision"], 3)


if __name__ == "__main__":
    unittest.main()
