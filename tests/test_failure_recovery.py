"""이미지 처리, 파일 저장, 초기화 및 예외 응답의 장애 복구 검증."""

import errno
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from PIL import Image

import main
from core import naify_api_work, naify_cache, naify_config, naify_file_io
from core import naify_image_fetcher as fetcher, naify_image_optimizer as optimizer


def make_webp() -> bytes:
    """실제 픽셀 데이터가 포함된 테스트용 WebP 생성."""
    with io.BytesIO() as output:
        Image.new("RGB", (24, 24), "blue").save(output, format="WEBP")
        image_bytes = output.getvalue()

    return image_bytes


class GenerationFailureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.image_id = "a" * 64
        self.source = make_webp()
        self.config = naify_config.NaifyConfig()
        self.original_revision = fetcher.cache_revision
        self.addCleanup(setattr, fetcher, "cache_revision", self.original_revision)

    def make_request(self, regenerate: bool = False) -> fetcher.GenerationRequest:
        """일반 생성 또는 강제 재생성 요청 구성."""
        request = fetcher.GenerationRequest(
            self.image_id, naify_config.NaifySecrets(), self.config, "scene",
            force_regeneration=regenerate
        )

        return request

    def test_invalid_webp_is_502_and_never_saved(self) -> None:
        with patch.object(fetcher, "get_image_from_cache", return_value=None), \
                patch.object(fetcher, "generate_image_stream", return_value=b"RIFF\x04\x00\x00\x00WEBP"), \
                patch.object(naify_cache, "save_image_to_cache") as save:
            with self.assertRaises(HTTPException) as raised:
                fetcher.process_generation_request(self.make_request())

        self.assertEqual(raised.exception.status_code, 502)
        save.assert_not_called()
        self.assertIsNone(fetcher.active_generation)

    def test_encoder_failure_returns_valid_original_without_cache(self) -> None:
        with patch.object(fetcher, "get_image_from_cache", return_value=None), \
                patch.object(fetcher, "generate_image_stream", return_value=self.source), \
                patch.object(Image.Image, "save", side_effect=OSError("encoder failed")), \
                patch.object(naify_cache, "save_image_to_cache") as save:
            result = fetcher.process_generation_request(self.make_request())

        self.assertEqual(result, self.source)
        save.assert_not_called()
        self.assertEqual(fetcher.cache_revision, self.original_revision)

    def test_normal_generation_survives_cache_save_failure(self) -> None:
        with patch.object(fetcher, "get_image_from_cache", return_value=None), \
                patch.object(fetcher, "generate_image_stream", return_value=self.source), \
                patch.object(naify_cache, "save_image_to_cache", side_effect=OSError(errno.ENOSPC, "full")), \
                patch.object(naify_cache, "trim_cache") as trim:
            result = fetcher.process_generation_request(self.make_request())

        with Image.open(io.BytesIO(result)) as image:
            image.load()
            self.assertEqual(image.format, "WEBP")

        trim.assert_not_called()
        self.assertEqual(fetcher.cache_revision, self.original_revision)

    def test_regeneration_save_failure_preserves_previous_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            destination = root / f"{self.image_id}.webp"
            destination.write_bytes(self.source)

            with patch.object(naify_cache, "CACHE_DIR", root), \
                    patch.object(fetcher, "generate_image_stream", return_value=self.source), \
                    patch.object(naify_file_io.os, "replace", side_effect=OSError(errno.ENOSPC, "full")):
                with self.assertRaises(HTTPException) as raised:
                    fetcher.process_generation_request(self.make_request(regenerate=True))

            self.assertEqual(raised.exception.status_code, 507)
            self.assertEqual(destination.read_bytes(), self.source)
            self.assertEqual(list(root.iterdir()), [destination])

    def test_regeneration_optimization_failure_preserves_previous_file(self) -> None:
        with patch.object(fetcher, "generate_image_stream", return_value=self.source), \
                patch.object(fetcher, "optimize_image", side_effect=optimizer.ImageOptimizationError("encoder failed")), \
                patch.object(naify_cache, "save_image_to_cache") as save:
            with self.assertRaises(HTTPException) as raised:
                fetcher.process_generation_request(self.make_request(regenerate=True))

        self.assertEqual(raised.exception.status_code, 500)
        save.assert_not_called()

    def test_trim_failure_keeps_successful_regeneration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(naify_cache, "CACHE_DIR", root), \
                    patch.object(fetcher, "generate_image_stream", return_value=self.source), \
                    patch.object(naify_cache, "trim_cache", side_effect=PermissionError("denied")):
                result = fetcher.process_generation_request(self.make_request(regenerate=True))

            self.assertEqual((root / f"{self.image_id}.webp").read_bytes(), result)

        self.assertEqual(fetcher.cache_revision, self.original_revision + 1)
        self.assertIsNone(fetcher.active_generation)


class StorageFailureTests(unittest.TestCase):
    def test_cleanup_failure_preserves_original_storage_error(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "config.json"
            destination.write_text("original", encoding="utf-8")
            original_error = OSError(errno.ENOSPC, "full")
            with patch.object(naify_file_io.os, "replace", side_effect=original_error), \
                    patch.object(Path, "unlink", side_effect=PermissionError("denied")):
                with self.assertRaises(OSError) as raised:
                    naify_file_io.write_bytes_atomically(destination, b"replacement")

            self.assertIs(raised.exception, original_error)
            self.assertEqual(destination.read_text(encoding="utf-8"), "original")

    def test_config_commit_success_survives_cache_trim_failure(self) -> None:
        original_config = main.naify_config
        original_store = main.naify_preset_store
        self.addCleanup(setattr, main, "naify_config", original_config)
        self.addCleanup(setattr, main, "naify_preset_store", original_store)
        config = naify_config.NaifyConfig()
        config.generation.steps = 33

        with patch.object(main, "save_config_store") as save, \
                patch.object(naify_cache, "trim_cache", side_effect=PermissionError("denied")):
            main.update_config(config, SimpleNamespace(headers={"origin": "http://127.0.0.1:8000"}))

        save.assert_called_once()
        self.assertEqual(main.naify_config.generation.steps, 33)

    def test_storage_error_response_hides_filesystem_details(self) -> None:
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        with patch.object(naify_cache, "get_cache_status", side_effect=OSError(errno.ENOSPC, "private path")):
            response = client.get("/cache/status")

        self.assertEqual(response.status_code, 507)
        self.assertEqual(response.json(), {"detail": "Insufficient storage space"})

    def test_invalid_header_key_does_not_contact_novelai(self) -> None:
        with patch.object(naify_api_work.httpx, "get") as get:
            self.assertEqual(naify_api_work.validate_api_key("invalid\nkey"), "invalid")
            self.assertEqual(naify_api_work.validate_api_key("한글"), "invalid")

        get.assert_not_called()


class StartupFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_config_is_preserved_and_startup_error_is_redacted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            damaged = '{"private prompt":'
            path.write_text(damaged, encoding="utf-8")

            with patch.object(main, "ensure_data_dirs"), \
                    patch.object(naify_config, "CONFIG_PATH", path), \
                    patch.object(main, "print_log") as log:
                with self.assertRaises(RuntimeError) as raised:
                    async with main.lifespan(main.app):
                        self.fail("Invalid configuration must prevent startup")

            self.assertIn("config.json", str(raised.exception))
            self.assertNotIn("private prompt", str(raised.exception))
            self.assertEqual(path.read_text(encoding="utf-8"), damaged)
            self.assertIn("Startup failed", log.call_args.kwargs["content"])


if __name__ == "__main__":
    unittest.main()
