"""공개 개발 릴리스 선택과 실행 파일 검증 회귀 테스트."""

import ctypes
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import main
from core import naify_updater as updater

CURRENT = updater.BuildInfo("a" * 40, 10)
EXE = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\x00\x00" + bytes(128)
HASH = hashlib.sha256(EXE).hexdigest()


def release(number: int = 11, commit: str = "b" * 40) -> dict:
    """공식 개발 릴리스 모의 메타데이터."""
    tag = "dev-" + commit[:7]
    data = {
        "draft": False, "prerelease": True, "tag_name": tag,
        "target_commitish": commit,
        "body": f"Naify-Update: {number} {commit} {len(EXE)} {HASH}",
        "assets": [{
            "name": "Naify.exe", "state": "uploaded", "size": len(EXE),
            "digest": "sha256:" + HASH,
            "browser_download_url": f"https://github.com/{updater.REPOSITORY}/releases/download/{tag}/Naify.exe"
        }]
    }

    return data


class UpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(patch.stopall)
        patch.object(updater, "log_update").start()

    def test_select_highest_build_and_ignore_older(self) -> None:
        selected = updater.select_update([release(9), release(12, "c" * 40), release()], CURRENT)
        self.assertEqual(selected.build.number, 12)
        self.assertIsNone(updater.select_update([release(9), release(10)], CURRENT))

    def test_stable_channel_selects_only_newer_stable_version(self) -> None:
        stable = release(12, "c" * 40)
        stable["prerelease"] = False
        stable["tag_name"] = "v1.2.1"
        stable["assets"][0]["browser_download_url"] = f"https://github.com/{updater.REPOSITORY}/releases/download/v1.2.1/Naify.exe"
        current = updater.BuildInfo("a" * 40, 10, "stable", "v1.2.0")
        selected = updater.select_update([release(99), stable], current)
        self.assertEqual(selected.build.version, "v1.2.1")
        self.assertIsNone(updater.select_update([stable], CURRENT))
        self.assertIsNone(updater.select_update([stable], updater.BuildInfo("a" * 40, 20, "stable", "v1.3.0")))

    def test_reject_external_url_draft_bad_digest(self) -> None:
        external = release()
        external["assets"][0]["browser_download_url"] = "https://example.com/Naify.exe"
        draft = release()
        draft["draft"] = True
        invalid = release()
        invalid["assets"][0]["digest"] = "sha256:" + "0" * 64
        self.assertIsNone(updater.select_update([external, draft, invalid], CURRENT))

    def test_download_verified_exe_without_replacing_current(self) -> None:
        update = updater.select_update([release()], CURRENT)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "Naify.exe"
            target.write_bytes(b"original")
            response = MagicMock()
            response.iter_bytes.return_value = iter([EXE[:64], EXE[64:]])
            with patch.object(updater.httpx, "stream") as stream:
                stream.return_value.__enter__.return_value = response
                plan = updater.download_update(update, target)
            self.assertEqual(target.read_bytes(), b"original")
            self.assertEqual(plan.staged.read_bytes(), EXE)
            self.assertEqual(plan.staged.parent, target.parent)
            progress = updater.get_update_progress()
            self.assertEqual(progress, {"stage": "verifying", "received": len(EXE), "total": len(EXE)})

    def test_slow_download_has_no_total_time_limit(self) -> None:
        update = updater.select_update([release()], CURRENT)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "Naify.exe"
            target.write_bytes(b"original")
            response = MagicMock()

            def chunks():
                yield EXE[:64]
                yield EXE[64:]

            response.iter_bytes.return_value = chunks()
            with patch.object(updater.httpx, "stream") as stream, \
                    patch.object(updater.time, "monotonic", side_effect=[0, 181, 600, 601]):
                stream.return_value.__enter__.return_value = response
                plan = updater.download_update(update, target)
                self.assertEqual(stream.call_args.kwargs["timeout"].read, 60.0)
            self.assertEqual(plan.staged.read_bytes(), EXE)
            self.assertEqual(target.read_bytes(), b"original")

    def test_oversized_download_rejected(self) -> None:
        update = updater.select_update([release()], CURRENT)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "Naify.exe"
            target.write_bytes(b"original")
            response = MagicMock()
            response.iter_bytes.return_value = iter([EXE + b"x"])
            with patch.object(updater.httpx, "stream") as stream:
                stream.return_value.__enter__.return_value = response
                with self.assertRaisesRegex(ValueError, "exceeds expected size"):
                    updater.download_update(update, target)
            self.assertEqual(list(Path(directory).iterdir()), [target])

    def test_corrupt_download_removed(self) -> None:
        update = updater.select_update([release()], CURRENT)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "Naify.exe"
            target.write_bytes(b"original")
            response = MagicMock()
            response.iter_bytes.return_value = iter([b"x" * len(EXE)])
            with patch.object(updater.httpx, "stream") as stream:
                stream.return_value.__enter__.return_value = response
                with self.assertRaises(ValueError):
                    updater.download_update(update, target)
            self.assertEqual(list(Path(directory).iterdir()), [target])
            self.assertEqual(target.read_bytes(), b"original")

    def test_source_mode_and_manager_origin(self) -> None:
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        with patch.object(updater, "get_current_build", return_value=None):
            self.assertEqual(client.get("/update").json(), {"supported": False, "available": False})
            self.assertEqual(client.post("/update/install").status_code, 403)
            response = client.post("/update/install", headers={
                "Origin": "http://127.0.0.1:8000", "X-Naify-Action": "install-update"
            })
            self.assertEqual(response.status_code, 409)

    def test_progress_endpoint_reports_actual_bytes(self) -> None:
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        updater.set_update_progress("downloading", 256, 1024)
        try:
            self.assertEqual(client.get("/update/progress").json(),
                             {"stage": "downloading", "received": 256, "total": 1024})
        finally:
            updater.set_update_progress("idle")

    def test_helper_failure_does_not_shutdown_server(self) -> None:
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        update = updater.select_update([release()], CURRENT)
        plan = updater.UpdatePlan(Path("Naify.exe"), Path("test.update"), HASH)
        with patch.object(updater, "get_current_build", return_value=CURRENT), \
                patch.object(updater, "check_for_update", return_value=update), \
                patch.object(updater, "download_update", return_value=plan), \
                patch.object(updater, "start_update_helper", side_effect=OSError("helper failed")), \
                patch.object(updater, "log_update"), \
                patch.object(main, "begin_shutdown") as shutdown:
            response = client.post("/update/install", headers={
                "Origin": "http://127.0.0.1:8000", "X-Naify-Action": "install-update"
            })
        self.assertEqual(response.status_code, 502)
        shutdown.assert_not_called()
        self.assertIsNone(updater.pending_update)

    def test_status_reports_new_version(self) -> None:
        client = TestClient(main.app, base_url="http://127.0.0.1:8000")
        with patch.object(updater, "get_current_build", return_value=CURRENT), \
                patch.object(updater, "check_for_update", return_value=updater.select_update([release()], CURRENT)):
            response = client.get("/update")
        self.assertEqual(response.json()["latest"], "bbbbbbb")
        self.assertTrue(response.json()["available"])


@unittest.skipUnless(os.name == "nt", "Windows PowerShell replacement")
class WindowsReplacementTests(unittest.TestCase):
    def test_helper_replaces_and_preserves_backup(self) -> None:
        with tempfile.TemporaryDirectory(prefix="Naify update ") as directory:
            root = Path(directory)
            target = root / "Naify test.exe"
            staged = root / ".naify-test.update"
            system = Path(os.environ["SystemRoot"]) / "System32"
            shutil.copyfile(system / "whoami.exe", target)
            shutil.copyfile(system / "hostname.exe", staged)
            old = target.read_bytes()
            new = staged.read_bytes()
            plan = updater.UpdatePlan(target, staged, hashlib.sha256(new).hexdigest())
            log = root / "update.log"
            args, env = updater.replacement_command(plan, 2147483647, log)
            result = subprocess.run(args, env=env, capture_output=True, timeout=90)
            self.assertEqual(result.returncode, 0, log.read_text(encoding="utf-8-sig") if log.exists() else result.stderr)
            self.assertEqual(target.read_bytes(), new)
            self.assertEqual(Path(str(target) + ".naify-previous.exe").read_bytes(), old)
            message = log.read_text(encoding="utf-8-sig").strip()
            self.assertIn("Helper started | PID", message)
            self.assertIn("Naify application process exited", message)
            self.assertIn("Executable replaced", message)
            self.assertIn("Update installed | PID ", message)
            pid = int(message.rsplit(" ", 1)[-1])
            # 실행된 테스트용 프로세스 종료 이후 임시 EXE 정리.
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
            kernel.OpenProcess.restype = ctypes.c_void_p
            kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            kernel.WaitForSingleObject.restype = ctypes.c_ulong
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel.OpenProcess(0x00100000, False, pid)
            if handle:
                try:
                    self.assertEqual(kernel.WaitForSingleObject(handle, 10000), 0)
                finally:
                    kernel.CloseHandle(handle)
            else:
                self.assertEqual(ctypes.get_last_error(), 87)
            self.assertFalse(staged.exists())

    def test_helper_rejects_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / "Naify.exe"
            staged = root / ".naify-test.update"
            target.write_bytes(b"old")
            staged.write_bytes(b"new")
            log = root / "update.log"
            plan = updater.UpdatePlan(target, staged, "0" * 64)
            args, env = updater.replacement_command(plan, 2147483647, log)
            result = subprocess.run(args, env=env, capture_output=True, timeout=90)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Update integrity check failed", log.read_text(encoding="utf-8-sig"))
            self.assertEqual(target.read_bytes(), b"old")
            self.assertFalse(staged.exists())


if __name__ == "__main__":
    unittest.main()
