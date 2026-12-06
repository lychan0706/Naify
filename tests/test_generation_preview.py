"""활성 생성 프리뷰의 형식 검증 및 수명주기 회귀 테스트."""

import base64
import json
import unittest
from unittest.mock import MagicMock, Mock, patch
from test_stream_progress import mock_client_stream

from fastapi.testclient import TestClient

import main
from core import naify_api_work, naify_image_fetcher
from core.naify_config import NaifyConfig, NaifySecrets

JPEG = b"\xff\xd8\xffpreview"
WEBP = b"RIFF\x04\x00\x00\x00WEBP"


class GenerationPreviewTests(unittest.TestCase):
    def test_stream_preview_callback_and_malformed_frame(self) -> None:
        response = Mock(status_code=200)
        response.iter_lines.return_value = iter([
            "event: intermediate", 'data: {"step_ix": 0, "image":"invalid"}', "",
            "event: intermediate", "data: " + json.dumps({
                "step_ix": 1, "image": base64.b64encode(JPEG).decode("ascii")
            }), "",
            "event: final", "data: " + json.dumps({"image": base64.b64encode(WEBP).decode("ascii")}), ""
        ])
        previews = []
        with patch.object(naify_api_work.httpx, "AsyncClient") as client:
            stream = MagicMock()
            client.return_value = mock_client_stream(response, stream)
            result = naify_api_work.generate_image_stream(
                "id", NaifySecrets(), NaifyConfig(), "scene",
                on_preview=lambda data, kind: previews.append((data, kind))
            )
        self.assertEqual(result, WEBP)
        self.assertEqual(previews, [(JPEG, "image/jpeg")])

    def test_preview_limit_and_format(self) -> None:
        self.assertIsNone(naify_api_work.decode_generation_preview("invalid"))
        self.assertIsNone(naify_api_work.decode_generation_preview(base64.b64encode(b"html").decode()))
        with patch.object(naify_api_work, "MAX_PREVIEW_BYTES", 3):
            self.assertIsNone(naify_api_work.decode_generation_preview(base64.b64encode(JPEG).decode()))

    def test_latest_preview_endpoint_and_expiry(self) -> None:
        active = {"id": "a", "started_at": 1.0, "progress": 0, "stage": "requesting"}
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        with patch.object(naify_image_fetcher, "active_generation", active), \
                patch.object(naify_image_fetcher, "preview_revision", 0), \
                patch.object(naify_image_fetcher, "latest_preview", None):
            naify_image_fetcher.set_generation_preview(JPEG, "image/jpeg")
            naify_image_fetcher.set_generation_preview(WEBP, "image/webp")
            self.assertEqual(active["preview_revision"], 2)
            self.assertEqual(active["stage"], "streaming")
            self.assertEqual(client.get("/generation/preview/2").status_code, 403)
            headers = {"X-Naify-Action": "read-preview"}
            self.assertEqual(client.get("/generation/preview/1", headers=headers).status_code, 404)
            response = client.get("/generation/preview/2", headers=headers)
            self.assertEqual(response.content, WEBP)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual(response.headers["content-type"], "image/webp")
            with patch.object(naify_image_fetcher, "active_generation", None):
                self.assertEqual(client.get("/generation/preview/2", headers=headers).status_code, 404)


if __name__ == "__main__":
    unittest.main()
