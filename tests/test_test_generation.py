"""테스트 생성의 독립 설정, 저장소 및 공유 대기열 검증."""

import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

import main
from core import naify_cache, naify_image_fetcher as fetcher
from core.naify_config import NaifyConfig, NaifySecrets
from core.naify_regeneration import read_regeneration_metadata


class TestGenerationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.normal = root / "cache"
        self.normal.mkdir()
        self.test = root / "test_cache"
        self.client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        self.headers = {"Origin": "http://127.0.0.1:8000", "X-Naify-Action": "test-generate"}
        self.config = NaifyConfig()
        self.config.prompt.base_prompt = "saved base"
        self.config.generation.steps = 28
        self.body = {
            "token": "a" * 64,
            "generation": {**self.config.generation.model_dump(), "steps": 31, "width": 3008, "height": 1216},
            "prompt_settings": {"base_prompt": "temporary base", "negative_prompt": "temporary UC"},
            "webp_quality": 73,
            "prompt": "test scene", "char1": "first", "char2": "", "char3": "third"
        }
        with io.BytesIO() as output:
            Image.new("RGB", (32, 32), "blue").save(output, format="WEBP")
            self.source = output.getvalue()

    def test_independent_cache_and_round_trip_settings(self) -> None:
        normal_id = fetcher.make_image_id("test scene", "first", "", "third")
        (self.normal / (normal_id + ".webp")).write_bytes(b"ordinary cached image")
        with patch.object(naify_cache, "CACHE_DIR", self.normal), \
                patch.object(naify_cache, "TEST_CACHE_DIR", self.test), \
                patch.object(main, "naify_config", self.config), \
                patch.object(main, "naify_secrets", NaifySecrets()), \
                patch.object(fetcher, "generate_image_stream", return_value=self.source) as generate, \
                patch.object(fetcher, "get_image_from_cache", side_effect=AssertionError("ordinary lookup")), \
                patch.object(main, "save_config_store") as save:
            worker = fetcher.start_generation_worker()
            try:
                with patch.object(main.app.state, "generation_worker", worker, create=True):
                    responses = [self.client.post("/test/generate", json=self.body, headers={
                        **self.headers, "X-Naify-Resolution-Priority": "width"
                    }) for _ in range(2)]
                self.assertEqual([response.status_code for response in responses], [200, 200])
                ids = [response.headers["X-Naify-Image-Id"] for response in responses]
                self.assertNotEqual(ids[0], ids[1])
                self.assertEqual(generate.call_count, 2)
                for call in generate.call_args_list:
                    self.assertEqual(call.kwargs["naify_config"].cache.test_webp_quality, 73)
                    self.assertEqual(call.kwargs["naify_config"].cache.webp_quality, 90)
                    self.assertEqual(call.kwargs["naify_config"].generation.steps, 31)
                    self.assertEqual(call.kwargs["naify_config"].generation.width, 3008)
                    self.assertEqual(call.kwargs["naify_config"].generation.height, 512)
                    self.assertEqual(call.kwargs["naify_config"].prompt.base_prompt, "temporary base")
                    self.assertEqual(call.kwargs["char3"], "third")
                status = self.client.get("/test-cache/status", headers={"X-Naify-Action": "read-test-cache"})
                self.assertEqual(status.json()["image_count"], 2)
                self.assertEqual(self.client.get("/cache/status").json()["image_count"], 1)
                self.assertEqual(self.client.get("/cache/image/" + ids[0]).status_code, 404)
                self.assertEqual(self.client.get("/test-cache/image/" + normal_id).status_code, 404)
                for image_id, response in zip(ids, responses):
                    image_path = self.test / (image_id + ".webp")
                    self.assertEqual(image_path.read_bytes(), response.content)
                    metadata = self.client.get("/test-cache/image/" + image_id + "/metadata",
                                               headers={"X-Naify-Action": "read-metadata"}).json()
                    self.assertEqual(metadata["metadata"]["generation"]["steps"], 31)
                    self.assertEqual(metadata["metadata"]["prompt_settings"]["negative_prompt"], "temporary UC")
                    self.assertEqual(metadata["metadata"]["char3"], "third")
                    self.assertNotIn("nai_api_key", str(metadata))
                self.assertEqual(self.config.cache.test_webp_quality, 90)
                self.assertEqual(self.config.generation.steps, 28)
                self.assertEqual(self.config.prompt.base_prompt, "saved base")
                save.assert_not_called()
                self.assertEqual(self.client.delete("/test-cache/image/" + ids[0],
                    headers={**self.headers, "X-Naify-Action": "delete-test-image"}).status_code, 200)
                self.assertEqual(naify_cache.get_cache_status(test=True)["image_count"], 1)
                self.assertEqual(self.client.delete("/test-cache",
                    headers={**self.headers, "X-Naify-Action": "clear-test-cache"}).json(), {"deleted_count": 1})
                self.assertEqual((self.normal / (normal_id + ".webp")).read_bytes(), b"ordinary cached image")
            finally:
                fetcher.stop_generation_worker(worker)

    def test_test_generation_requires_origin_action_and_valid_token(self) -> None:
        with patch.object(fetcher, "fetch_image") as fetch:
            self.assertEqual(self.client.post("/test/generate", json=self.body).status_code, 403)
            self.assertEqual(self.client.post("/test/generate", json={**self.body, "token": "../bad"},
                                              headers=self.headers).status_code, 400)
            self.assertEqual(self.client.post("/test/generate", json={**self.body, "webp_quality": 101},
                                              headers=self.headers).status_code, 422)
            self.assertEqual(self.client.get("/test-cache/status").status_code, 403)
            self.assertEqual(self.client.delete("/test-cache").status_code, 403)
            fetch.assert_not_called()

    def test_test_cache_limit_does_not_trim_ordinary_images(self) -> None:
        with patch.object(naify_cache, "CACHE_DIR", self.normal), \
                patch.object(naify_cache, "TEST_CACHE_DIR", self.test), \
                patch.object(naify_cache, "TEST_CACHE_MAX_SIZE", 6):
            naify_cache.save_image_to_cache("a" * 64, b"ordinary")
            naify_cache.save_image_to_cache("b" * 64, b"1234", test=True)
            naify_cache.save_image_to_cache("c" * 64, b"5678", test=True)
            naify_cache.trim_cache(self.config.cache, test=True)
            self.assertEqual(naify_cache.get_cache_size(test=True), 4)
            self.assertEqual(naify_cache.get_cache_size(), 8)

    def test_active_test_job_exposes_token_only_while_running(self) -> None:
        request = fetcher.GenerationRequest(
            "a" * 64, NaifySecrets(), self.config, "scene", test_token="b" * 64
        )
        def generate(**kwargs) -> bytes:
            self.assertEqual(fetcher.get_queue_snapshot()["active"]["test_token"], "b" * 64)
            image = self.source
            return image
        with patch.object(naify_cache, "CACHE_DIR", self.normal), \
                patch.object(naify_cache, "TEST_CACHE_DIR", self.test), \
                patch.object(fetcher, "generate_image_stream", side_effect=generate):
            result = fetcher.process_generation_request(request)
            self.assertIsNone(fetcher.get_queue_snapshot()["active"])
            self.assertEqual(read_regeneration_metadata(result)["prompt"], "scene")


if __name__ == "__main__":
    unittest.main()
