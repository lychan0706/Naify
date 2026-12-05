"""생성 대기열 취소 및 로그 출력 검증."""

import unittest
from concurrent.futures import Future
from queue import Queue
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from core import naify_image_fetcher
from core.naify_config import NaifyConfig, NaifySecrets
import main


class PendingGenerationCancellationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.original_queue = naify_image_fetcher.generation_request_queue
        self.original_worker_exiting = naify_image_fetcher.worker_exiting.is_set()
        naify_image_fetcher.worker_exiting.clear()
        self.queue = Queue()
        naify_image_fetcher.generation_request_queue = self.queue

    def tearDown(self) -> None:
        naify_image_fetcher.generation_request_queue = self.original_queue
        if self.original_worker_exiting:
            naify_image_fetcher.worker_exiting.set()
        else:
            naify_image_fetcher.worker_exiting.clear()

    def enqueue(self, image_id: str) -> Future[bytes]:
        future = Future()
        request = naify_image_fetcher.GenerationRequest(
            image_id, NaifySecrets(), NaifyConfig(), "prompt", future
        )
        self.queue.put(request)
        return future

    async def test_route_does_not_duplicate_worker_log(self) -> None:
        self.enqueue("already-waiting")
        with patch.object(main.naify_image_fetcher, "make_image_id", return_value="image-id"), \
                patch.object(main.naify_image_fetcher, "fetch_image", return_value=b"webp"), \
                patch.object(main.app.state, "generation_worker", object(), create=True), \
                patch.object(main, "print_log") as logger:
            response = await main.get_image("prompt")
        self.assertEqual(response.body, b"webp")
        logger.assert_not_called()

    async def test_queued_log_is_compact(self) -> None:
        self.enqueue("already-waiting")
        worker = SimpleNamespace(is_alive=lambda: True)
        future: Future[bytes] = Future()
        future.set_result(b"webp")
        with patch.object(naify_image_fetcher, "get_image_from_cache", return_value=None), \
                patch.object(naify_image_fetcher, "Future", return_value=future), \
                patch.object(naify_image_fetcher, "print_log") as logger:
            data = await naify_image_fetcher.fetch_image("image-id", None, None, "prompt", worker)
        self.assertEqual(data, b"webp")
        logger.assert_any_call("image-id", "Queued")

    async def test_cached_log_is_compact(self) -> None:
        self.enqueue("already-waiting")
        with patch.object(naify_image_fetcher, "get_image_from_cache", return_value=b"webp"), \
                patch.object(naify_image_fetcher, "print_log") as logger:
            data = await naify_image_fetcher.fetch_image("image-id", None, None, "prompt", None)
        self.assertEqual(data, b"webp")
        logger.assert_any_call("image-id", "Cache hit")

    def test_pending_requests_are_cancelled_and_queue_accounting_finishes(self) -> None:
        first = self.enqueue("first")
        second = self.enqueue("second")

        cancelled_count = naify_image_fetcher.cancel_pending_requests()

        self.assertEqual(cancelled_count, 2)
        self.assertEqual(self.queue.qsize(), 0)
        self.assertEqual(self.queue.unfinished_tasks, 0)
        for future in (first, second):
            with self.assertRaises(HTTPException) as raised:
                future.result()
            self.assertEqual(raised.exception.status_code, 503)
            self.assertEqual(raised.exception.detail, "Image generation request cancelled")

    def test_in_progress_request_is_not_cancelled(self) -> None:
        active = self.enqueue("active")
        self.queue.get_nowait()  # Worker가 이미 가져간 요청 모사.
        pending = self.enqueue("pending")

        cancelled_count = naify_image_fetcher.cancel_pending_requests()

        self.assertEqual(cancelled_count, 1)
        self.assertFalse(active.done())
        with self.assertRaises(HTTPException):
            pending.result()
        active.set_result(b"webp")
        self.queue.task_done()
        self.assertEqual(self.queue.unfinished_tasks, 0)

    def test_empty_queue_is_safe(self) -> None:
        self.assertEqual(naify_image_fetcher.cancel_pending_requests(), 0)
        self.assertEqual(self.queue.unfinished_tasks, 0)

    def test_endpoint_rejects_untrusted_requests(self) -> None:
        request = SimpleNamespace(headers={"origin": "http://evil.example", "x-naify-action": "cancel-pending"})
        with self.assertRaises(HTTPException) as raised:
            main.cancel_pending_generation_requests(request)
        self.assertEqual(raised.exception.status_code, 403)

    def test_endpoint_returns_cancelled_count(self) -> None:
        self.enqueue("one")
        request = SimpleNamespace(headers={"origin": "http://127.0.0.1:8000", "x-naify-action": "cancel-pending"})
        original_shutting_down = main.app.state.shutting_down
        try:
            main.app.state.shutting_down = False
            result = main.cancel_pending_generation_requests(request)
        finally:
            main.app.state.shutting_down = original_shutting_down
        self.assertEqual(result, {"cancelled_count": 1})


if __name__ == "__main__":
    unittest.main()
