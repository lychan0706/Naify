"""실제 Manager의 데스크톱 및 모바일 브라우저 기본 회귀 검증."""

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://127.0.0.1:8000"


def run() -> None:
    with tempfile.TemporaryDirectory(prefix="naify-browser-") as directory:
        env = os.environ.copy()
        env.update(LOCALAPPDATA=directory, NAIFY_NO_BROWSER="1")
        # CI에서 제한된 80번 대신 임시 포트로 동일한 리스너 충돌 및 복구 검증.
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            blocker.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        compact_port = blocker.getsockname()[1]
        code = "import sys; from core import naify_server; naify_server.COMPACT_PORT = int(sys.argv[1]); import main; main.run()"
        server = subprocess.Popen([sys.executable, "-c", code, str(compact_port)], cwd=ROOT, env=env)
        try:
            with httpx.Client(trust_env=False) as client:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    try:
                        if client.get(ORIGIN + "/server/status", timeout=1).status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.2)
                else:
                    raise RuntimeError("Manager startup failed")
                assert client.get(ORIGIN + "/server/status").json()["compact_available"] is False
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    desktop = browser.new_context(viewport={"width": 1280, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
                    page = desktop.new_page()
                    errors = []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.goto(ORIGIN)
                    expect(page.locator("#dashboard-overview")).to_be_visible()
                    expect(page.locator("#overview-port-status")).to_contain_text("8000")
                    expect(page.locator("#tutorial-counter")).to_have_text("1 / 4")
                    page.locator("#tour-key-help summary").click()
                    expect(page.locator("#tour-key-help a")).to_be_visible()
                    page.locator("#tutorial-next").click()
                    expect(page.locator("#tutorial-counter")).to_have_text("2 / 4")
                    base = page.locator("#base_prompt")
                    original = client.get(ORIGIN + "/config").json()
                    original_name = client.get(ORIGIN + "/presets").json()["active_preset"]
                    for name in ("예시 그림체", "예시 그림체 2"):
                        page.locator("#tour-example").click()
                        expect(page.locator("#preset-select")).to_have_value(name)
                        expect(base).to_have_value("masterpiece, best quality, very aesthetic, incredibly absurdres, highly detailed")
                        assert client.get(ORIGIN + "/config").json()["prompt"]["negative_prompt"].endswith("bad portrait, sketch")
                    preserved = client.get(ORIGIN + "/presets/config", params={"name": original_name},
                                           headers={"X-Naify-Action": "read-preset"}).json()
                    assert preserved["prompt"] == original["prompt"]
                    assert preserved["generation"] == original["generation"]
                    page.locator("#tutorial-next").click()
                    page.locator("#tutorial-copy").click()
                    assert ":8000/" in page.evaluate("navigator.clipboard.readText()")
                    page.locator("#tour-placement summary").click()
                    for location in ("profile", "user-note"):
                        page.locator("#tour-location").select_option(location)
                        page.locator("#tour-location-image").evaluate("(img) => img.decode()")
                    page.locator("#tutorial-next").click()
                    expect(page.locator("#tutorial-counter")).to_have_text("4 / 4")
                    page.locator("#tutorial-next").click()
                    expect(page.locator("#tutorial-dialog")).not_to_be_visible()
                    page.locator("#tutorial-copy").click()
                    expect(page.locator("#rules-status")).to_contain_text("복사했어요")
                    blocker.close()
                    deadline = time.monotonic() + 15
                    while time.monotonic() < deadline:
                        if client.get(ORIGIN + "/server/status").json()["compact_available"]:
                            break
                        time.sleep(0.25)
                    else:
                        raise AssertionError("Port 80 did not recover")
                    assert client.get(f"http://127.0.0.1:{compact_port}/", follow_redirects=False).status_code == 307
                    expect(page.locator("#overview-port-status")).to_contain_text("정상")
                    page.locator("#tutorial-open").click()
                    page.locator("#tutorial-next").click()
                    page.locator("#tutorial-next").click()
                    assert ":8000/" not in page.locator("#tutorial-prompt").input_value()
                    page.locator("#tutorial-skip").click()
                    mobile = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
                    small = mobile.new_page()
                    small.on("pageerror", lambda error: errors.append(str(error)))
                    small.goto(ORIGIN)
                    expect(small.locator("#dashboard-overview")).to_be_visible()
                    small.locator("#dashboard-toggle").click()
                    expect(small.locator("#dashboard-overview")).not_to_be_visible()
                    small.reload()
                    expect(small.locator("#dashboard-overview")).not_to_be_visible()
                    expect(small.locator("#tutorial-dialog")).not_to_be_visible()
                    small.locator("#tutorial-open").click()
                    expect(small.locator("#tutorial-counter")).to_have_text("1 / 4")
                    small.locator("#tutorial-next").click()
                    small.locator("#tutorial-next").click()
                    expect(small.locator("#tutorial-counter")).to_have_text("3 / 4")
                    expect(small.locator("#tutorial-copy")).to_be_visible()
                    small.locator("#tutorial-copy").click()
                    small.locator("#tutorial-skip").click()
                    assert not errors, errors
                    mobile.close()
                    desktop.close()
                    browser.close()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    client.post(ORIGIN + "/shutdown", headers={"Origin": ORIGIN})
                    server.wait(timeout=10)
        finally:
            blocker.close()
            if server.poll() is None:
                server.terminate()
                server.wait(timeout=10)


if __name__ == "__main__":
    run()
