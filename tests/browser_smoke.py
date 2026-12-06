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
        code = (
            "import sys; from pathlib import Path; from unittest.mock import patch; "
            "patch.object(Path, 'home', return_value=Path(sys.argv[2])).start(); "
            "from core import naify_server, naify_api_work; "
            "naify_server.COMPACT_PORT = int(sys.argv[1]); "
            "naify_api_work.validate_api_key = lambda key: "
            "'valid' if key == 'test-novelai-token' else 'invalid' if key else 'missing'; "
            "import main; main.run()"
        )
        server = subprocess.Popen([sys.executable, "-c", code, str(compact_port), directory], cwd=ROOT, env=env)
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
                    expect(page.locator("#onboarding-title")).to_have_text("1. NovelAI API 키 등록")
                    expect(page.locator("#api-key")).to_be_in_viewport()
                    page.mouse.click(5, 5)
                    expect(page.locator("#onboarding")).to_be_visible()
                    page.locator("#api-key").fill("wrong-test-token")
                    page.locator("#save-api-key").click()
                    expect(page.locator("#api-key-save-status")).to_contain_text("잘못된 API 키")
                    expect(page.locator("#log-alert")).to_be_visible()
                    expect(page.locator("#onboarding-title")).to_have_text("1. NovelAI API 키 등록")
                    page.locator("#api-key").fill("test-novelai-token")
                    page.locator("#save-api-key").click()
                    expect(page.locator("#onboarding-title")).to_have_text("2. 프롬프트 설정")
                    page.locator("#onboarding-preset").click()
                    expect(page.locator("#base_prompt")).to_have_value("clean lineart, detailed background")
                    page.locator("#prompt-tab-nega").click()
                    expect(page.locator("#negative_prompt")).to_have_value("blurry, low quality")
                    page.locator("#onboarding-save").click()
                    expect(page.locator("#onboarding-title")).to_have_text("3. 크랙 연동")
                    assert client.get(ORIGIN + "/config").json()["prompt"]["base_prompt"] == "clean lineart, detailed background"
                    expect(page.locator(".tutorial-application-grid img:visible")).to_have_count(2)
                    page.locator("#tutorial-copy").click()
                    expect(page.locator("#onboarding-title")).to_have_text("이 탭을 닫지 마세요!")
                    assert ":8000/" in page.evaluate("navigator.clipboard.readText()")
                    page.locator("#onboarding-finish").click()
                    expect(page.locator("#onboarding")).not_to_be_visible()

                    page.locator("#tab-logs").click()
                    expect(page.locator("#log-alert")).not_to_be_visible()
                    expect(page.locator("#log-error-help")).to_be_visible()
                    page.locator("#log-filter").select_option("error")
                    errors_only = page.locator("#server-log-output > div:visible")
                    expect(errors_only).to_have_count(1)
                    expect(errors_only).to_contain_text("HTTP 401")
                    page.locator("#copy-logs").click()
                    copied_logs = page.evaluate("navigator.clipboard.readText()")
                    assert "API 키 인증 실패" in copied_logs
                    assert "wrong-test-token" not in copied_logs and "test-novelai-token" not in copied_logs

                    page.locator("#tutorial-open").click()
                    for index in range(4):
                        if index:
                            page.locator("#tutorial-next").click()
                        expect(page.locator("#tutorial-counter")).to_have_text(f"{index + 1} / 4")
                        for img in page.locator("[data-tutorial-page]:visible img").all():
                            img.scroll_into_view_if_needed()
                            expect(img).to_be_visible()
                            img.evaluate("(img) => img.decode()")
                    page.locator("#tutorial-done").click()
                    expect(page.locator("#tutorial-dialog")).not_to_be_visible()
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
                    page.locator("#faq-open").click()
                    expect(page.locator("#faq-dialog details")).to_have_count(12)
                    question = page.locator("#faq-dialog details").first
                    question.locator("summary").click()
                    expect(question.locator("p")).to_be_visible()
                    page.locator("#onboarding-start").click()
                    page.locator("#onboarding-keep-key").click()
                    expect(page.locator("#base_prompt")).to_have_value("clean lineart, detailed background")
                    page.locator("#base_prompt").fill("temporary draft")
                    page.locator("#onboarding-keep-settings").click()
                    expect(page.locator("#base_prompt")).to_have_value("clean lineart, detailed background")
                    assert ":8000/" not in page.locator("#tutorial-prompt").input_value()
                    page.locator("#onboarding-stop").click()
                    mobile = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
                    small = mobile.new_page()
                    small.on("pageerror", lambda error: errors.append(str(error)))
                    small.goto(ORIGIN)
                    expect(small.locator("#dashboard-overview")).to_be_visible()
                    expect(small.locator("#onboarding")).not_to_be_visible()
                    small.locator("#faq-open").click()
                    small.locator("#onboarding-start").click()
                    expect(small.locator("#api-key")).to_be_in_viewport()
                    small.locator("#onboarding-keep-key").click()
                    small.locator("#prompt-tab-base").click()
                    expect(small.locator("#base_prompt")).to_be_in_viewport()
                    small.set_viewport_size({"width": 430, "height": 740})
                    small.locator("#onboarding-keep-settings").click()
                    expect(small.locator(".tutorial-application-grid img:visible")).to_have_count(2)
                    small.locator("#onboarding-stop").click()
                    small.locator("#dashboard-toggle").click()
                    expect(small.locator("#dashboard-overview")).not_to_be_visible()
                    small.reload()
                    expect(small.locator("#dashboard-overview")).not_to_be_visible()
                    small.locator("#tutorial-open").click()
                    expect(small.locator("#tutorial-counter")).to_have_text("1 / 4")
                    small.locator('[data-tutorial-index="3"]').click()
                    expect(small.locator("#tutorial-counter")).to_have_text("4 / 4")
                    small.locator("#tutorial-close").click()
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
