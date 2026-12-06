"""일반 및 테스트 캐시의 즐겨찾기 보호 검증."""

import tempfile
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from core import naify_cache
from core.naify_config import CacheConfig


class CacheFavoriteTests(unittest.TestCase):
    def test_favorite_protection_and_explicit_clear(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            normal = root / "cache"
            normal.mkdir()
            test_dir = root / "test_cache"
            with patch.object(naify_cache, "CACHE_DIR", normal), \
                    patch.object(naify_cache, "TEST_CACHE_DIR", test_dir), \
                    patch.object(naify_cache, "TEST_CACHE_MAX_SIZE", 1):
                for test in (False, True):
                    first, second = "a" * 64, "b" * 64
                    naify_cache.save_image_to_cache(first, b"saved", test=test)
                    naify_cache.save_image_to_cache(second, b"other", test=test)
                    self.assertTrue(naify_cache.set_cache_favorite(first, True, test=test))
                    naify_cache.save_image_to_cache(first, b"replacement", test=test)
                    directory_path = test_dir if test else normal
                    os.utime(directory_path / f"{first}.webp", (2, 2))
                    os.utime(directory_path / f"{second}.webp", (1, 1))
                    status = naify_cache.get_cache_status(test=test)
                    self.assertTrue(next(image for image in status["images"] if image["id"] == first)["favorite"])
                    with self.assertRaises(naify_cache.FavoriteImageError):
                        naify_cache.delete_image_from_cache(first, test=test)
                    naify_cache.trim_cache(CacheConfig(max_cache_size=1), test=test)
                    self.assertEqual(naify_cache.get_image_from_cache(first, test=test), b"replacement")
                    self.assertIsNone(naify_cache.get_image_from_cache(second, test=test))
                    self.assertEqual(naify_cache.clear_cache(test=test), 0)
                    self.assertEqual(naify_cache.clear_cache(test=test, include_favorites=True), 1)
                    self.assertEqual(naify_cache.get_cache_status(test=test)["image_count"], 0)

    def test_newest_survives_capacity_limit(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(naify_cache, "CACHE_DIR", root):
                old, new = "a" * 64, "b" * 64
                naify_cache.save_image_to_cache(old, b"favorite")
                naify_cache.set_cache_favorite(old, True)
                naify_cache.save_image_to_cache(new, b"new image")
                os.utime(root / f"{old}.webp", (1, 1))
                os.utime(root / f"{new}.webp", (2, 2))
                naify_cache.trim_cache(CacheConfig(max_cache_size=1))
                self.assertEqual(naify_cache.get_image_from_cache(new), b"new image")
                self.assertEqual(naify_cache.get_image_from_cache(old), b"favorite")

    def test_favorite_api_and_unfavorite(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image_id = "a" * 64
            with patch.object(naify_cache, "CACHE_DIR", root):
                naify_cache.save_image_to_cache(image_id, b"saved")
                client = TestClient(main.app, base_url="http://127.0.0.1:8000")
                url = "/cache/image/" + image_id
                origin = {"Origin": "http://127.0.0.1:8000"}
                favorite_headers = {**origin, "X-Naify-Action": "set-favorite"}
                delete_headers = {**origin, "X-Naify-Action": "delete-image"}
                self.assertEqual(client.put(url + "/favorite", json={"favorite": True}).status_code, 403)
                self.assertEqual(client.put(url + "/favorite", json={"favorite": True}, headers=favorite_headers).status_code, 200)
                self.assertEqual(client.delete(url, headers=delete_headers).status_code, 409)
                self.assertEqual(client.put(url + "/favorite", json={"favorite": False}, headers=favorite_headers).status_code, 200)
                self.assertEqual(client.delete(url, headers=delete_headers).status_code, 200)

    def test_independent_quality_defaults(self) -> None:
        config = CacheConfig(webp_quality=75)
        self.assertEqual(config.test_webp_quality, 90)
        config.test_webp_quality = 85
        self.assertEqual(config.webp_quality, 75)
