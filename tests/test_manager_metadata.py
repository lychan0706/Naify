"""Manager 캐시 메타데이터 조회 API 검증."""

import io
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

import main
from core.naify_config import NaifyConfig
from core.naify_image_optimizer import optimize_image
from core.naify_regeneration import make_regeneration_metadata


class ManagerMetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        self.path = "/cache/image/" + "a" * 64 + "/metadata"
        self.headers = {"X-Naify-Action": "read-metadata"}
        with io.BytesIO() as output:
            Image.new("RGB", (32, 32)).save(output, format="WEBP")
            self.image_bytes = output.getvalue()

    def test_metadata_returns_generation_and_prompt_without_secrets(self) -> None:
        config = NaifyConfig()
        config.generation.steps = 31
        config.prompt.base_prompt = "base"
        image_bytes = optimize_image(
            self.image_bytes,
            metadata=make_regeneration_metadata("scene", "character", "", "", config)
        )
        with patch.object(main.naify_cache, "get_image_from_cache", return_value=image_bytes):
            response = self.client.get(self.path, headers=self.headers)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["available"])
        self.assertEqual(data["metadata"]["prompt"], "scene")
        self.assertEqual(data["metadata"]["char1"], "character")
        self.assertEqual(data["metadata"]["generation"]["steps"], 31)
        self.assertEqual(data["metadata"]["prompt_settings"]["base_prompt"], "base")
        self.assertNotIn("nai_api_key", data["metadata"])
        self.assertNotIn("cache", data["metadata"])

    def test_legacy_cache_without_metadata(self) -> None:
        with patch.object(main.naify_cache, "get_image_from_cache", return_value=self.image_bytes):
            response = self.client.get(self.path, headers=self.headers)

        self.assertEqual(response.json(), {"available": False, "metadata": None})

    def test_metadata_requires_manager_action_header(self) -> None:
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 403)

    def test_missing_image_returns_404(self) -> None:
        with patch.object(main.naify_cache, "get_image_from_cache", return_value=None):
            response = self.client.get(self.path, headers=self.headers)

        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main()
