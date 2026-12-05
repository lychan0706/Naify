"""비동기 이미지 대기, 대기열 취소 및 Worker 장애 복구 검증."""

import asyncio
import threading
import unittest
from concurrent.futures import Future
from queue import Queue
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from fastapi import HTTPException

import main
from core import naify_image_fetcher as fetcher, naify_logger
from core.naify_config import NaifyConfig, NaifySecrets


class AsyncGenerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.queue: Queue[fetcher.GenerationRequest | None] = Queue()
        self.queue_patch = patch.object(fetcher, "generation_request_queue", self.queue)
        self.queue_patch.start()
        self.addCleanup(self.queue_patch.stop)
        self.event_patch = patch.object(fetcher, "worker_exiting", threading.Event())
        self.event_patch.start()
        self.addCleanup(self.event_patch.stop)

    def make_request(self, image_id: str) -> fetcher.GenerationRequest:
        request = fetcher.GenerationRequest(image_id, NaifySecrets(), NaifyConfig(), "prompt")

        return request

    async def test_waiting_requests_do_not_block_manager_endpoints(self) -> None:
        worker = SimpleNamespace(is_alive=lambda: True)
        tasks: list[asyncio.Task[httpx.Response]] = []
        origin = "http://127.0.0.1:8000"
        transport = httpx.ASGITransport(app=main.app)

        with patch.object(main.app.state, "generation_worker", worker, create=True), \
                patch.object(main.app.state, "shutting_down", False), \
                patch.object(fetcher, "get_image_from_cache", return_value=None):
            async with httpx.AsyncClient(transport=transport, base_url=origin) as client:
                try:
                    # 기본 동기 처리 스레드 풀의 40개 토큰을 초과하는 대기 요청.
                    tasks = [
                        asyncio.create_task(client.get("/get_image", params={"prompt": str(index)}))
                        for index in range(45)
                    ]
                    async with asyncio.timeout(5):
                        while self.queue.qsize() < len(tasks):
                            await asyncio.sleep(0.01)

                    config_response = await asyncio.wait_for(client.get("/config"), timeout=3)
                    self.assertEqual(config_response.status_code, 200)

                    cancel_response = await asyncio.wait_for(client.post(
                        "/queue/cancel_pending",
                        headers={"Origin": origin, "X-Naify-Action": "cancel-pending"}
                    ), timeout=3)
                    self.assertEqual(cancel_response.status_code, 200)
                    self.assertEqual(cancel_response.json(), {"cancelled_count": 45})

                    responses = await asyncio.wait_for(asyncio.gather(*tasks), timeout=5)
                    self.assertTrue(all(response.status_code == 503 for response in responses))
                    self.assertEqual(self.queue.unfinished_tasks, 0)
                finally:
                    fetcher.cancel_pending_requests()
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)

    async def test_http_task_cancellation_preserves_worker_future(self) -> None:
        request = self.make_request("image")
        worker = SimpleNamespace(is_alive=lambda: True)
        task = asyncio.create_task(fetcher.wait_for_generation(request, worker))
        await asyncio.sleep(0)
        task.cancel()

        with self.assertRaises(asyncio.CancelledError):
            await task

        self.assertFalse(request.future.cancelled())
        request.future.set_result(b"webp")
        await asyncio.sleep(0)

    async def test_dead_worker_drains_pending_requests(self) -> None:
        first = self.make_request("first")
        second = self.make_request("second")
        self.queue.put(first)
        self.queue.put(second)

        worker = SimpleNamespace(is_alive=lambda: False)
        with patch.object(fetcher, "WORKER_CHECK_INTERVAL", 0.001):
            with self.assertRaises(HTTPException) as caught:
                await fetcher.wait_for_generation(first, worker)

        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(self.queue.qsize(), 0)
        self.assertEqual(self.queue.unfinished_tasks, 0)
        for request in (first, second):
            with self.assertRaises(HTTPException) as raised:
                request.future.result()
            self.assertEqual(raised.exception.detail, "Image generation worker stopped")

    async def test_worker_exception_completes_active_and_pending_futures(self) -> None:
        first = self.make_request("first")
        second = self.make_request("second")
        self.queue.put(first)
        self.queue.put(second)
        with patch.object(fetcher, "process_generation_request", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                await asyncio.to_thread(fetcher.generation_request_queue_processor)

        self.assertTrue(fetcher.worker_exiting.is_set())
        self.assertEqual(self.queue.unfinished_tasks, 0)
        for request in (first, second):
            with self.assertRaises(HTTPException) as raised:
                request.future.result()
            self.assertEqual(raised.exception.status_code, 503)


class QueueBoundaryTests(unittest.TestCase):
    def test_request_submitted_during_cancel_survives(self) -> None:
        queue: Queue[fetcher.GenerationRequest | None] = Queue()
        first = fetcher.GenerationRequest("first", NaifySecrets(), NaifyConfig(), "prompt")
        later = fetcher.GenerationRequest("later", NaifySecrets(), NaifyConfig(), "prompt")

        def submit_later(future: Future[bytes]) -> None:
            queue.put(later)

        first.future.add_done_callback(submit_later)
        queue.put(first)

        with patch.object(fetcher, "generation_request_queue", queue):
            cancelled_count = fetcher.cancel_pending_requests()

        self.assertEqual(cancelled_count, 1)
        self.assertEqual(queue.qsize(), 1)
        self.assertIs(queue.get_nowait(), later)
        self.assertFalse(later.future.done())
        queue.task_done()
        self.assertEqual(queue.unfinished_tasks, 0)

    def test_cancel_preserves_worker_stop_signal(self) -> None:
        queue: Queue[fetcher.GenerationRequest | None] = Queue()
        queue.put(fetcher.GenerationRequest("first", NaifySecrets(), NaifyConfig(), "prompt"))
        queue.put(None)

        with patch.object(fetcher, "generation_request_queue", queue):
            cancelled_count = fetcher.cancel_pending_requests()

        self.assertEqual(cancelled_count, 1)
        self.assertIsNone(queue.get_nowait())
        queue.task_done()
        self.assertEqual(queue.unfinished_tasks, 0)


class LoggerIsolationTests(unittest.TestCase):
    def test_console_error_does_not_prevent_log_history(self) -> None:
        seen = naify_logger.last_log_id
        with patch("builtins.print", side_effect=OSError("closed output")):
            naify_logger.print_log(content="test")
        new_logs = naify_logger.wait_for_logs(seen)
        self.assertIn("SERVER | test", new_logs[-1][1])

    def test_blocked_console_does_not_hold_log_condition(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        def slow_print(*args: object, **kwargs: object) -> None:
            entered.set()
            release.wait(timeout=3)

        with patch("builtins.print", side_effect=slow_print):
            thread = threading.Thread(target=naify_logger.print_log, kwargs={"content": "slow"})
            thread.start()
            try:
                self.assertTrue(entered.wait(timeout=1))
                acquired = naify_logger.log_condition.acquire(timeout=0.5)
                try:
                    self.assertTrue(acquired)
                finally:
                    if acquired:
                        naify_logger.log_condition.release()
            finally:
                release.set()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
