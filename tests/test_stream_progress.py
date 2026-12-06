"""NovelAI 스트리밍 응답과 진행률 처리 검증."""

import base64
import json
import unittest
from collections.abc import Iterator
from unittest.mock import MagicMock, Mock, patch

import httpx
from fastapi import HTTPException

from core import naify_api_work, naify_config


WEBP = b"RIFF\x04\x00\x00\x00WEBP"


async def async_lines(response):
    for line in response.iter_lines():
        yield line


def mock_client_stream(response, stream):
    """동기 테스트 응답을 비동기 HTTPX 스트림으로 연결."""
    from unittest.mock import MagicMock
    response.aiter_lines = lambda: async_lines(response)
    stream.return_value.__aenter__.return_value = response
    client = MagicMock()
    client.__aenter__.return_value.stream = stream
    return client


class StreamProgressTests(unittest.TestCase):
    def test_sse_parser_handles_split_event_and_trailing_event(self) -> None:
        lines = [
            ": heartbeat", "event: intermediate",
            'data: {"step_ix": 0,', 'data: "steps": 2}',
            "", 'event: final',
            'data: {"image": "ZGF0YQ=="}'
        ]
        events = list(naify_api_work.iter_generation_events(lines))
        self.assertEqual(events[0], ("intermediate", {"step_ix": 0, "steps": 2}))
        self.assertEqual(events[1][0], "final")

    def test_stream_returns_webp_and_reports_actual_progress(self) -> None:
        lines = [
            "event: intermediate",
            'data: {"step_ix": 0, "steps": 4, "image": "preview-ignored"}', "",
            "event: intermediate",
            'data: {"step_ix": 2, "steps": 4, "image": "preview-ignored"}', "",
            "event: final",
            "data: " + json.dumps({"image": base64.b64encode(WEBP).decode("ascii")}), ""
        ]
        response = Mock(status_code=200)
        response.iter_lines.return_value = iter(lines)
        stream = MagicMock()
        client = mock_client_stream(response, stream)

        progress = []
        with patch.object(naify_api_work.httpx, "AsyncClient", return_value=client):
            image = naify_api_work.generate_image_stream(
                "image-id", naify_config.NaifySecrets(),
                naify_config.NaifyConfig(), "scene", "girl",
                on_progress=progress.append
            )

        self.assertEqual(image, WEBP)
        self.assertEqual(progress, [25, 75])
        args, kwargs = stream.call_args
        self.assertEqual(args, ("POST", naify_api_work.NAI_STREAM_URL))
        self.assertEqual(kwargs["json"]["parameters"]["stream"], "sse")

    def test_final_event_stops_stream_before_late_timeout(self) -> None:
        def lines() -> Iterator[str]:
            yield "event: final"
            yield "data: " + json.dumps({"image": base64.b64encode(WEBP).decode("ascii")})
            yield ""
            raise httpx.ReadTimeout("late timeout")

        response = Mock(status_code=200)
        response.iter_lines.return_value = lines()
        with patch.object(naify_api_work.httpx, "AsyncClient") as client:
            stream = MagicMock()
            client.return_value = mock_client_stream(response, stream)
            result = naify_api_work.generate_image_stream(
                "id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "scene"
            )

        self.assertEqual(result, WEBP)

    def test_done_terminates_event_parser(self) -> None:
        def lines() -> Iterator[str]:
            yield "data: [DONE]"
            yield ""
            raise httpx.ReadTimeout("late timeout")

        self.assertEqual(list(naify_api_work.iter_generation_events(lines())), [])

    def test_stream_fails_without_final_image(self) -> None:
        response = Mock(status_code=200)
        response.iter_lines.return_value = iter([
            "event: intermediate", 'data: {"step_ix": 1, "steps": 2}', ""
        ])
        with patch.object(naify_api_work.httpx, "AsyncClient") as client:
            stream = MagicMock()
            client.return_value = mock_client_stream(response, stream)
            with self.assertRaises(HTTPException) as caught:
                naify_api_work.generate_image_stream(
                    "id", naify_config.NaifySecrets(),
                    naify_config.NaifyConfig(), "scene"
                )
        self.assertEqual(caught.exception.status_code, 502)

    def test_total_generation_deadline(self) -> None:
        import asyncio
        response = Mock(status_code=200)
        async def stalled():
            await asyncio.sleep(1)
            yield ""
        stream = MagicMock()
        client = mock_client_stream(response, stream)
        response.aiter_lines = stalled
        with patch.object(naify_api_work.httpx, "AsyncClient", return_value=client), \
                patch.object(naify_api_work, "GENERATION_TIMEOUT", 0.01):
            with self.assertRaises(HTTPException) as caught:
                naify_api_work.generate_image_stream("id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "scene")
        self.assertEqual(caught.exception.status_code, 504)

    def test_stream_rejects_rate_limit_without_retry(self) -> None:
        response = Mock(status_code=429, text='{"message":"locked"}')
        response.json.return_value = {"message": "locked"}
        with patch.object(naify_api_work.httpx, "AsyncClient") as client:
            stream = MagicMock()
            client.return_value = mock_client_stream(response, stream)
            with self.assertRaises(HTTPException) as caught:
                naify_api_work.generate_image_stream(
                    "id", naify_config.NaifySecrets(),
                    naify_config.NaifyConfig(), "scene"
                )
        self.assertEqual(caught.exception.status_code, 503)
        stream.assert_called_once()


if __name__ == "__main__":
    unittest.main()
