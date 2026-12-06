"""Windows onefile windowed Naify 간 실제 다운로드·교체·재실행 통합 검증."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ORIGIN = "http://127.0.0.1:8000"
HEADERS = {"Origin": ORIGIN, "X-Naify-Action": "install-update"}


def wait_for_server(client: httpx.Client, timeout: float = 60) -> dict:
    """실제 Manager API의 응답까지 대기."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            response = client.get(ORIGIN + "/config", timeout=1)
            response.raise_for_status()
            config = response.json()
            return config
        except (httpx.HTTPError, ValueError):
            time.sleep(0.25)
    raise TimeoutError("Naify server did not start")


def run(source: Path, destination: Path) -> None:
    """테스트 전용 릴리스 조회를 제외한 실제 배포 경로 검증."""
    source_bytes = source.read_bytes()
    target_bytes = destination.read_bytes()
    expected_hash = hashlib.sha256(target_bytes).hexdigest()
    downloads = []

    class DownloadHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            downloads.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(target_bytes)))
            self.end_headers()
            self.wfile.write(target_bytes)

    with tempfile.TemporaryDirectory(prefix="Naify actual update ") as directory:
        root = Path(directory)
        target = root / "Naify test.exe"
        target.write_bytes(source_bytes)
        data = root / "local" / "Naify"
        log = data / "update.log"
        diagnostics = data / "update-helper.log"
        http = ThreadingHTTPServer(("127.0.0.1", 0), DownloadHandler)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        env = os.environ.copy()
        env.update({
            "LOCALAPPDATA": str(root / "local"),
            "NAIFY_TEST_DOWNLOAD_URL": f"http://127.0.0.1:{http.server_port}/Naify.exe",
            "NAIFY_TEST_DOWNLOAD_SIZE": str(len(target_bytes)),
            "NAIFY_TEST_DOWNLOAD_HASH": expected_hash,
            "NAIFY_NO_BROWSER": "1"
        })
        old = subprocess.Popen([str(target)], cwd=root, env=env)
        restarted_pid = None
        try:
            with httpx.Client(trust_env=False) as client:
                initial = wait_for_server(client)
                response = client.get(ORIGIN + "/update", timeout=10)
                response.raise_for_status()
                assert response.json()["available"] is True, response.text
                initial["generation"]["steps"] = 31
                response = client.put(ORIGIN + "/config", json=initial, headers={"Origin": ORIGIN})
                response.raise_for_status()
                response = client.post(ORIGIN + "/update/install", headers=HEADERS, timeout=60)
                response.raise_for_status()
                assert "restarting" in response.json()["message"]
                old.wait(timeout=90)
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline:
                    message = log.read_text(encoding="utf-8") if log.exists() else ""
                    match = re.search(r"Update installed \| PID (\d+)", message)
                    if match:
                        restarted_pid = int(match.group(1))
                        break
                    if "Update failed |" in message:
                        raise AssertionError(message)
                    time.sleep(0.25)
                assert restarted_pid is not None, "Replacement did not complete"
                assert target.read_bytes() == target_bytes, "Destination EXE mismatch"
                backup = Path(str(target) + ".naify-previous.exe")
                assert backup.read_bytes() == source_bytes, "Original EXE backup mismatch"
                assert downloads == ["/Naify.exe"], downloads
                config = wait_for_server(client)
                assert config["generation"]["steps"] == 31, "Saved settings not preserved"
                assert "Helper ready; graceful shutdown permitted" in message
                assert "Executable replaced" in message
                assert "Updated server startup confirmed" in message
                assert not list(root.glob(".naify-*.update")), "Temporary EXE not removed"
                response = client.post(ORIGIN + "/shutdown", headers={"Origin": ORIGIN})
                response.raise_for_status()
                # 교체된 onefile 부모 프로세스의 실제 종료 확인.
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    result = subprocess.run(["tasklist", "/FI", f"PID eq {restarted_pid}", "/FO", "CSV", "/NH"],
                                            capture_output=True, text=True, errors="replace")
                    if f'"{restarted_pid}"' not in result.stdout:
                        restarted_pid = None
                        break
                    time.sleep(0.25)
                assert restarted_pid is None, "Restarted process did not shut down"
                print("PASS: actual packaged Naify download, helper handshake, replacement, relaunch and config retention")
        finally:
            http.shutdown()
            http.server_close()
            if log.exists():
                print(log.read_text(encoding="utf-8", errors="replace"))
            if diagnostics.exists():
                print(diagnostics.read_text(encoding="utf-8", errors="replace"))
            if old.poll() is None:
                subprocess.run(["taskkill", "/PID", str(old.pid), "/T", "/F"], capture_output=True)
                old.wait(timeout=15)
            if restarted_pid is not None:
                subprocess.run(["taskkill", "/PID", str(restarted_pid), "/T", "/F"], capture_output=True)
                time.sleep(1)


if __name__ == "__main__":
    run(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
