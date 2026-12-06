"""실제 Chromium에서 Manager의 정적 화면과 모의 API 상호작용 검증."""

import json
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
CONFIG = {
    "generation": {
        "model": "nai-diffusion-4-5-full", "width": 1216, "height": 832,
        "steps": 28, "prompt_guidance": 7, "sampler": "k_euler_ancestral",
        "prompt_guidance_rescale": 0.4, "noise_schedule": "karras"
    },
    "prompt": {"base_prompt": "", "negative_prompt": ""},
    "cache": {"max_cache_size": 104857600, "webp_quality": 90}
}
IMAGES = [
    {"id": "a"*64, "path": "/cache/a.webp", "size": 2048, "modified_at": 2},
    {"id": "b"*64, "path": "/cache/b.webp", "size": 8192, "modified_at": 1}
]


def run() -> None:
    """모의 API 기반 데스크톱 및 모바일 실제 DOM 검증."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        page.add_init_script("""
            window.mockStreams = [];
            window.EventSource = class {
                constructor(url) {
                    this.listeners = {};
                    window.mockStreams.push(this);
                    setTimeout(() => this.onopen?.(), 10);
                }
                addEventListener(name, fn) { this.listeners[name] = fn; }
                close() {}
                emitQueue(data) { this.listeners.queue({data: JSON.stringify(data)}); }
                emitLog(id, message) { this.onmessage({lastEventId: String(id), data: JSON.stringify(message)}); }
            };
            window.confirm = () => true;
        """)

        def route_request(route) -> None:
            path = route.request.url.split("http://127.0.0.1:8000", 1)[-1].split("?", 1)[0]
            if path == "/":
                route.fulfill(path=ROOT / "web/index.html", content_type="text/html")
            elif path.startswith("/static/"):
                route.fulfill(path=ROOT / "web" / path.split("/")[-1])
            elif path == "/presets":
                route.fulfill(json={"active_preset": "default", "names": ["default", "other"]})
            elif path == "/config":
                if route.request.method == "PUT":
                    CONFIG.update(route.request.post_data_json)
                    route.fulfill(status=200, json=None)
                else:
                    route.fulfill(json=CONFIG)
            elif path == "/secrets/status":
                route.fulfill(json={"configured": True, "validation": "valid"})
            elif path == "/cache/status":
                route.fulfill(json={"image_count": 2, "cache_size": 10240, "images": IMAGES})
            elif path.endswith("/metadata"):
                route.fulfill(json={"available": True, "metadata": {"prompt": "sample", "generation": CONFIG["generation"]}})
            elif "/regenerate/" in path:
                route.fulfill(json={"regenerated": True})
            elif path.startswith("/cache/image/"):
                route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20"><rect width="30" height="20" fill="blue"/></svg>')
            else:
                route.fulfill(status=404, json={"detail": "not found"})

        page.route("http://127.0.0.1:8000/**", route_request)
        page.goto("http://127.0.0.1:8000/")
        expect(page.locator("#dirty-status")).to_have_text("모든 설정 저장됨")
        expect(page.locator("#save-button")).to_be_disabled()
        page.locator("#steps").fill("31")
        expect(page.locator("#dirty-status")).to_contain_text("1개")
        expect(page.locator("#save-button")).to_be_enabled()
        page.locator("#revert-settings").click()
        expect(page.locator("#steps")).to_have_value("28")
        page.locator("#steps").fill("32")
        page.keyboard.press("Control+s")
        expect(page.locator("#dirty-status")).to_have_text("모든 설정 저장됨")
        expect(page.locator("#steps")).to_have_value("32")
        print("PASS: settings dirty, revert, keyboard save")

        page.locator("#tab-cache").click()
        expect(page.locator("#panel-settings")).to_be_hidden()
        expect(page.locator("#cache-gallery figure")).to_have_count(2)
        page.locator("#cache-sort").select_option("size")
        expect(page.locator("#cache-gallery figure").first).to_have_attribute("data-image-id", "b"*64)
        page.locator("#thumbnail-size").fill("240")
        assert page.evaluate("document.documentElement.style.getPropertyValue('--thumbnail-size')") == "240px"
        page.locator("#cache-gallery figure .cache-image-link").first.click()
        expect(page.locator("#image-dialog")).to_be_visible()
        expect(page.locator("#image-metadata")).to_contain_text("sample")
        expect(page.locator("#image-position")).to_have_text("1 / 2")
        page.locator("#image-next").click()
        expect(page.locator("#image-position")).to_have_text("2 / 2")
        expect(page.locator("#image-next")).to_be_disabled()
        page.locator("#image-dialog-close").click()
        print("PASS: gallery sorting, sizing, metadata and navigation")

        page.evaluate("""() => {
          const stream = mockStreams[0];
          stream.emitQueue({active:{id:'running',started_at:Date.now()/1000,progress:20},waiting:['queued'],count:1,cache_revision:0});
          window.runningNode = document.querySelector('.running');
          stream.emitQueue({active:{id:'running',started_at:Number(runningNode.dataset.startedAt || 0),progress:40},waiting:['queued'],count:1,cache_revision:0});
        }""")
        # 동일 시작 시각의 두 스냅샷에 대한 DOM 유지 확인.
        assert page.evaluate("""() => {
          const stream=mockStreams[0], start=Date.now()/1000;
          const q={active:{id:'same',started_at:start,progress:10},waiting:['queued'],count:1,cache_revision:0};
          stream.emitQueue(q);
          const node=document.querySelector('.running');
          q.active.progress=80; stream.emitQueue(q);
          return node===document.querySelector('.running') && node.getAttribute('aria-valuenow')==='80';
        }""")
        expect(page.locator("#overview-waiting")).to_have_text("1")
        page.locator("#tab-logs").click()
        page.evaluate("""() => {
          mockStreams[0].emitLog(1,'[00:00:00.000] abcdef | Queued');
          mockStreams[0].emitLog(2,'[00:00:00.000] abcdef | Warning | cache failed');
          mockStreams[0].emitLog(3,'[00:00:00.000] abcdef | Failed | HTTPException');
        }""")
        page.locator("#log-filter").select_option("warning")
        expect(page.locator("#server-log-output > div:visible")).to_have_count(1)
        expect(page.locator("#server-log-output > div:visible")).to_contain_text("Warning")
        assert page.evaluate("mockStreams.length") == 1
        print("PASS: progress animation DOM, log filter, persistent SSE")

        page.set_viewport_size({"width": 390, "height": 844})
        page.locator("#tab-settings").click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#tab-cache").click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#tab-logs").click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors, errors
        print("PASS: 390px mobile layout, no page errors")
        browser.close()


if __name__ == "__main__":
    run()
