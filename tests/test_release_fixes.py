"""기존 릴리스의 설정, API, 캐시 및 수명주기 회귀 검증."""

import asyncio
import io
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException

from core import naify_api_work, naify_config, naify_image_fetcher, naify_logger, naify_file_io, naify_cache
import main


def image_archive(filename: str = "image.webp", data: bytes = b"RIFF\x04\x00\x00\x00WEBP") -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(filename, data)
    archive = buffer.getvalue()
    return archive


class ReleaseFixTests(unittest.TestCase):
    def test_resolution_keeps_last_edited_height(self) -> None:
        generation = naify_config.GenerationConfig(width=3008, height=1000)
        generation.fit_resolution("height")
        self.assertEqual((generation.width, generation.height), (2496, 1024))

    def test_resolution_keeps_last_edited_width(self) -> None:
        generation = naify_config.GenerationConfig(width=3008, height=1536)
        generation.fit_resolution("width")
        self.assertEqual((generation.width, generation.height), (3008, 512))

    def test_resolution_normalizes_to_multiples_of_64(self) -> None:
        generation = naify_config.GenerationConfig(width=1000, height=999999)
        generation.fit_resolution("width")
        self.assertEqual((generation.width, generation.height), (1024, 2496))

    def test_api_key_validation_distinguishes_auth_and_outage(self) -> None:
        with patch.object(naify_api_work.httpx, "get", return_value=Mock(status_code=200)):
            self.assertEqual(naify_api_work.validate_api_key("key"), "valid")
        with patch.object(naify_api_work.httpx, "get", return_value=Mock(status_code=401)):
            self.assertEqual(naify_api_work.validate_api_key("key"), "invalid")
        with patch.object(naify_api_work.httpx, "get", return_value=Mock(status_code=500)):
            self.assertEqual(naify_api_work.validate_api_key("key"), "unavailable")
        self.assertEqual(naify_api_work.validate_api_key(""), "missing")

    def test_invalid_api_key_does_not_replace_existing_key(self) -> None:
        request = SimpleNamespace(headers={"origin": "http://127.0.0.1:8000"})
        original = main.naify_secrets
        try:
            main.naify_secrets = naify_config.NaifySecrets(nai_api_key="previous")
            with patch.object(main.naify_api_work, "validate_api_key", return_value="invalid"), \
                    patch.object(main, "save_secrets") as save:
                with self.assertRaises(HTTPException) as raised:
                    main.update_secrets(naify_config.NaifySecrets(nai_api_key="wrong"), request)
            self.assertEqual(raised.exception.status_code, 401)
            self.assertEqual(main.naify_secrets.nai_api_key, "previous")
            save.assert_not_called()
        finally:
            main.naify_secrets = original

    def test_config_requires_manager_origin(self) -> None:
        with self.assertRaises(HTTPException) as caught:
            main.update_config(naify_config.NaifyConfig(), SimpleNamespace(headers={}))
        self.assertEqual(caught.exception.status_code, 403)

    def test_config_endpoint_prioritizes_last_edited_dimension(self) -> None:
        request = SimpleNamespace(headers={"origin": "http://127.0.0.1:8000", "x-naify-resolution-priority": "height"})
        original = main.naify_config
        original_store = main.naify_preset_store
        try:
            config = naify_config.NaifyConfig(generation={"width": 3008, "height": 1000})
            with patch.object(main, "save_config_store") as save, \
                    patch.object(main.naify_cache, "trim_cache") as trim:
                main.update_config(config, request)
            self.assertEqual((config.generation.width, config.generation.height), (2496, 1024))
            save.assert_called_once()
            self.assertEqual(main.naify_preset_store.active_config().generation.width, 2496)
            trim.assert_called_once_with(config.cache)
        finally:
            main.naify_config = original
            main.naify_preset_store = original_store

    def test_old_config_with_seed_still_loads(self) -> None:
        config = naify_config.NaifyConfig.model_validate({"generation": {"seed": 12345}})
        self.assertNotIn("seed", config.generation.model_dump())

    def test_legacy_config_migrates_to_default_preset(self) -> None:
        store = naify_config.NaifyConfigStore.model_validate({
            "generation": {"steps": 35},
            "prompt": {"base_prompt": "legacy"},
            "cache": {"max_images": 3}
        })
        self.assertEqual(store.active_preset, "default")
        self.assertEqual(store.active_config().generation.steps, 35)
        self.assertEqual(store.active_config().prompt.base_prompt, "legacy")
        self.assertNotIn("max_images", store.cache.model_dump())
        self.assertEqual(store.cache.webp_quality, 90)

    def test_preset_crud_and_switch_keeps_independent_settings(self) -> None:
        original_store, original_config = main.naify_preset_store, main.naify_config
        request = SimpleNamespace(headers={"origin": "http://127.0.0.1:8000", "x-naify-action": "manage-preset"})
        try:
            main.naify_preset_store = naify_config.NaifyConfigStore()
            main.naify_config = main.naify_preset_store.active_config()
            with patch.object(main, "save_config_store"), patch.object(main.naify_cache, "trim_cache"):
                main.create_preset(main.PresetName(name="quality"), request)
                main.activate_preset("quality", request)
                modified = main.naify_config.model_copy(deep=True)
                modified.generation.steps = 45
                main.update_config(modified, SimpleNamespace(headers={"origin": "http://127.0.0.1:8000"}))
                main.activate_preset("default", request)
                self.assertEqual(main.naify_config.generation.steps, 28)
                main.rename_preset("quality", main.PresetName(name="detailed"), request)
                self.assertIn("detailed", main.naify_preset_store.presets)
                main.delete_preset("default", request)
                self.assertEqual(main.naify_preset_store.active_preset, "detailed")
                with self.assertRaises(HTTPException):
                    main.delete_preset("detailed", request)
        finally:
            main.naify_preset_store, main.naify_config = original_store, original_config

    def test_read_preset_does_not_activate_or_save(self) -> None:
        store = naify_config.NaifyConfigStore()
        store.presets["other"] = naify_config.PresetConfig()
        store.presets["other"].generation.steps = 45
        config = store.active_config()
        request = SimpleNamespace(headers={"x-naify-action": "read-preset"})
        with patch.object(main, "naify_preset_store", store), \
                patch.object(main, "naify_config", config), \
                patch.object(main, "save_config_store") as save:
            preset = main.get_preset_config("other", request)
            self.assertEqual(preset.generation.steps, 45)
            preset.generation.steps = 50
            self.assertEqual(store.presets["other"].generation.steps, 45)
            self.assertEqual(store.active_preset, "default")
            self.assertEqual(main.naify_config.generation.steps, 28)
            save.assert_not_called()
            with self.assertRaises(HTTPException) as missing:
                main.get_preset_config("missing", request)
            self.assertEqual(missing.exception.status_code, 404)
            with self.assertRaises(HTTPException) as forbidden:
                main.get_preset_config("other", SimpleNamespace(headers={}))
            self.assertEqual(forbidden.exception.status_code, 403)

    def test_individual_cache_delete_keeps_other_images(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache_dir = Path(directory)
            first, second = "a" * 64, "b" * 64
            (cache_dir / f"{first}.webp").write_bytes(b"first")
            (cache_dir / f"{second}.webp").write_bytes(b"second")
            with patch.object(naify_cache, "CACHE_DIR", cache_dir):
                status = naify_cache.get_cache_status()
                self.assertEqual(len(status["images"]), 2)
                self.assertIn(str((cache_dir / f"{first}.webp").resolve()), [item["path"] for item in status["images"]])
                self.assertTrue(naify_cache.delete_image_from_cache(first))
                self.assertFalse(naify_cache.delete_image_from_cache(first))
                self.assertTrue((cache_dir / f"{second}.webp").exists())

    def test_log_waiter_wakes_up_on_new_log(self) -> None:
        seen = naify_logger.last_log_id
        result = []
        waiter = threading.Thread(target=lambda: result.extend(naify_logger.wait_for_logs(seen)))
        waiter.start()
        time.sleep(0.05)
        naify_logger.print_log(content="test log notification")
        waiter.join(timeout=0.5)
        self.assertFalse(waiter.is_alive(), "log waiter should wake before its one-second timeout")
        self.assertTrue(result)

    def test_localized_logs_keep_technical_details_and_severity(self) -> None:
        seen = naify_logger.last_log_id
        naify_logger.print_log("abcdef012345", "Queued")
        naify_logger.print_log("abcdef012345", "NovelAI HTTP 429 | NovelAI generation is temporarily limited")
        naify_logger.print_log("abcdef012345", "NovelAI HTTP 401 | NovelAI authentication failed")
        queued, limited, auth = (
            naify_logger.log_event(line) for _, line in naify_logger.wait_for_logs(seen)
        )
        self.assertEqual((queued["category"], queued["important"]), ("generation", False))
        self.assertEqual((limited["category"], limited["important"]), ("warning", False))
        self.assertEqual((auth["category"], auth["important"]), ("error", True))
        self.assertIn("abcdef | NovelAI HTTP 401 | 인증 실패", auth["message"])
        self.assertIn("API 키", auth["help"])

    def test_non_json_api_error_is_translated_to_502(self) -> None:
        response = Mock(status_code=503, text="Service Unavailable")
        response.json.side_effect = ValueError("not JSON")
        with patch.object(naify_api_work.httpx, "post", return_value=response):
            with self.assertRaises(HTTPException) as raised:
                naify_api_work.generate_image("id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "prompt")
        self.assertEqual(raised.exception.status_code, 502)

    def test_api_auth_failure_is_502(self) -> None:
        response = Mock(status_code=401, text="Unauthorized")
        response.json.return_value = {"message": "Unauthorized"}
        with patch.object(naify_api_work.httpx, "post", return_value=response):
            with self.assertRaises(HTTPException) as raised:
                naify_api_work.generate_image("id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "prompt")
        self.assertEqual((raised.exception.status_code, raised.exception.detail), (502, "NovelAI authentication failed"))

    def test_api_generation_limit_is_503_without_retry(self) -> None:
        response = Mock(status_code=429, text="Concurrent generation locked")
        response.json.return_value = {"message": "Concurrent generation locked"}
        with patch.object(naify_api_work.httpx, "post", return_value=response) as post:
            with self.assertRaises(HTTPException) as raised:
                naify_api_work.generate_image("id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "prompt")
        self.assertEqual(raised.exception.status_code, 503)
        post.assert_called_once()

    def test_api_timeout_and_connection_errors(self) -> None:
        cases = [(naify_api_work.httpx.ReadTimeout("timeout"), 504),
                 (naify_api_work.httpx.ConnectError("connection failed"), 502)]
        for error, status_code in cases:
            with self.subTest(error=type(error).__name__):
                with patch.object(naify_api_work.httpx, "post", side_effect=error) as post:
                    with self.assertRaises(HTTPException) as raised:
                        naify_api_work.generate_image("id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "prompt")
                self.assertEqual(raised.exception.status_code, status_code)
                post.assert_called_once()

    def test_invalid_image_archives_return_502(self) -> None:
        invalid_archives = [
            b"not a zip",
            image_archive("notes.txt", b"some notes"),
            image_archive(data=b"fake webp"),
        ]
        for archive in invalid_archives:
            with self.subTest(archive=archive[:12]):
                response = Mock(status_code=200, content=archive)
                with patch.object(naify_api_work.httpx, "post", return_value=response):
                    with self.assertRaises(HTTPException) as raised:
                        naify_api_work.generate_image("id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "prompt")
                self.assertEqual(raised.exception.status_code, 502)

    def test_zip_extraction_uses_webp_instead_of_first_file(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("meta.txt", "metadata")
            archive.writestr("image.webp", b"RIFF\x04\x00\x00\x00WEBP")
        self.assertEqual(naify_api_work.extract_image_from_zip(buffer.getvalue()), b"RIFF\x04\x00\x00\x00WEBP")

    def test_successful_201_image_response(self) -> None:
        response = Mock(status_code=201, content=image_archive())
        with patch.object(naify_api_work.httpx, "post", return_value=response):
            result = naify_api_work.generate_image("id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "prompt")
        self.assertTrue(result.startswith(b"RIFF"))

    def test_generation_request_omits_seed(self) -> None:
        response = Mock(status_code=200, content=b"zip-data")
        with patch.object(naify_api_work.httpx, "post", return_value=response) as post, \
                patch.object(naify_api_work, "extract_image_from_zip", return_value=b"webp"):
            naify_api_work.generate_image("id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "prompt")
        self.assertNotIn("seed", post.call_args.kwargs["json"]["parameters"])

    def test_atomic_save_keeps_previous_file_on_replace_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "config.json"
            destination.write_text("original", encoding="utf-8")
            with patch.object(naify_file_io.os, "replace", side_effect=OSError("replace failed")):
                with self.assertRaises(OSError):
                    naify_config.save_json_atomically(destination, "replacement")
            self.assertEqual(destination.read_text(encoding="utf-8"), "original")
            self.assertEqual(list(Path(directory).iterdir()), [destination])
            naify_config.save_json_atomically(destination, "replacement")
            self.assertEqual(destination.read_text(encoding="utf-8"), "replacement")

    def test_multi_character_payload_and_negative_alignment(self) -> None:
        config = naify_config.NaifyConfig(
            prompt={"base_prompt": "masterpiece", "negative_prompt": "low quality"}
        )
        for count in range(4):
            chars = ("red hair", "blue eyes", "green coat")
            payload = naify_api_work.build_payload(
                config, "two people, outdoors",
                *(chars[i] if i < count else "" for i in range(3))
            )
            params = payload["parameters"]
            self.assertEqual(payload["input"], "masterpiece, two people, outdoors")
            self.assertEqual(params["v4_prompt"]["caption"]["base_caption"], payload["input"])
            self.assertEqual(len(params["v4_prompt"]["caption"]["char_captions"]), count)
            self.assertEqual(len(params["v4_negative_prompt"]["caption"]["char_captions"]), count)
            self.assertFalse(params["v4_prompt"]["use_coords"])
            self.assertEqual(params["v4_negative_prompt"]["caption"]["base_caption"], "low quality")
        self.assertEqual(
            naify_api_work.build_payload(config, "", "", "blue hair", "")["parameters"]
            ["v4_prompt"]["caption"]["char_captions"][0]["char_caption"], "blue hair"
        )

    def test_get_image_uses_lowercase_query_parameters(self) -> None:
        import inspect
        signature = inspect.signature(main.get_image)
        self.assertEqual(list(signature.parameters), ["prompt", "char1", "char2", "char3"])
        self.assertEqual(signature.parameters["prompt"].default, inspect.Parameter.empty)
        for name in ("char1", "char2", "char3"):
            self.assertEqual(signature.parameters[name].default, "")
        self.assertFalse(hasattr(main, "parse_image_query"))

    def test_character_cache_id_distinguishes_roles(self) -> None:
        self.assertNotEqual(
            naify_image_fetcher.make_image_id("park", "red", "blue"),
            naify_image_fetcher.make_image_id("park", "blue", "red")
        )
        self.assertNotEqual(
            naify_image_fetcher.make_image_id("park"),
            naify_image_fetcher.make_image_id("park", "girl")
        )

    def test_character_cache_id_keeps_single_prompt_compatible(self) -> None:
        from hashlib import sha256
        prompt = "1girl, blue_eyes"
        expected = sha256(prompt.encode("utf-8")).hexdigest()
        self.assertEqual(naify_image_fetcher.make_image_id(prompt), expected)
        self.assertEqual(naify_image_fetcher.make_image_id(prompt, "", "", ""), expected)

    def test_character_cache_id_ignores_empty_slots(self) -> None:
        make_id = naify_image_fetcher.make_image_id
        self.assertEqual(make_id("park", "girl"), make_id("park", "", "girl"))
        self.assertEqual(make_id("park", "girl"), make_id("park", "", "", "girl"))
        self.assertEqual(make_id("park", "girl", "boy"), make_id("park", "", "girl", "boy"))
        self.assertNotEqual(make_id("park", "girl", "boy"), make_id("park", "boy", "girl"))

    def test_character_payload_sent_to_novelai(self) -> None:
        response = Mock(status_code=200, content=b"zip")
        with patch.object(naify_api_work.httpx, "post", return_value=response) as post, \
                patch.object(naify_api_work, "extract_image_from_zip", return_value=b"webp"):
            naify_api_work.generate_image("id", naify_config.NaifySecrets(), naify_config.NaifyConfig(), "scene", "girl", "boy")
        captions = post.call_args.kwargs["json"]["parameters"]["v4_prompt"]["caption"]
        self.assertEqual(captions["base_caption"], "scene")
        self.assertEqual([c["char_caption"] for c in captions["char_captions"]], ["girl", "boy"])

    def test_dead_worker_returns_503(self) -> None:
        stopped_worker = threading.Thread(target=lambda: None)
        with patch.object(naify_image_fetcher, "get_image_from_cache", return_value=None):
            with self.assertRaises(HTTPException) as raised:
                asyncio.run(naify_image_fetcher.fetch_image(
                    "id", naify_config.NaifySecrets(), naify_config.NaifyConfig(),
                    "prompt", stopped_worker
                ))
        self.assertEqual(raised.exception.status_code, 503)


class ShutdownStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_checks_stored_api_key_once(self) -> None:
        original = main.naify_secrets
        original_store, original_config = main.naify_preset_store, main.naify_config
        try:
            main.naify_secrets = naify_config.NaifySecrets(nai_api_key="stored-key")
            with patch.object(main.naify_api_work, "validate_api_key", return_value="valid") as validate, \
                    patch.object(main.threading, "Timer"), \
                    patch.object(main, "ensure_data_dirs"), \
                    patch.object(main, "load_config_store", return_value=naify_config.NaifyConfigStore()), \
                    patch.object(main, "load_secrets", return_value=main.naify_secrets):
                async with main.lifespan(main.app):
                    self.assertEqual(main.app.state.api_key_status, "valid")
            validate.assert_called_once_with("stored-key")
        finally:
            main.naify_secrets = original
            main.naify_preset_store, main.naify_config = original_store, original_config

    async def test_log_stream_closes_on_shutdown(self) -> None:
        request = SimpleNamespace(
            app=main.app,
            is_disconnected=AsyncMock(return_value=False)
        )
        release_waiter = threading.Event()

        def wait_for_logs_until_released(last_seen_id: int) -> list[tuple[int, str]]:
            release_waiter.wait(timeout=2.0)
            logs = [(1, "test log")]
            return logs

        main.app.state.shutting_down = False
        try:
            with patch.object(main, "wait_for_logs", side_effect=wait_for_logs_until_released):
                response = await main.stream_logs(request)
                next_event = asyncio.create_task(response.body_iterator.__anext__())
                await asyncio.sleep(0.05)
                main.app.state.shutting_down = True
                release_waiter.set()

                with self.assertRaises(StopAsyncIteration):
                    await asyncio.wait_for(next_event, timeout=2.0)
        finally:
            release_waiter.set()
            main.app.state.shutting_down = False


if __name__ == "__main__":
    unittest.main()
