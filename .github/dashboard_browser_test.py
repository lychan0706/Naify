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
        requests: list[str] = []
        generations: list[str] = []
        deleted: list[str] = []
        test_images: list[dict] = []
        test_payloads: list[dict] = []
        pending_test_routes: list = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        page.add_init_script("""
            window.mockStreams = [];
            window.cacheRequestsAfterPaint = [];
            const originalFetch = window.fetch;
            window.fetch = function(input, ...args) {
                if (String(input) === "/cache/status") {
                    const panel = document.getElementById("panel-cache");
                    window.cacheRequestsAfterPaint.push(!panel.hidden && panel.getBoundingClientRect().height > 0);
                }
                if (String(input) === "/update/install") {
                    return new Promise(resolve => setTimeout(() => resolve(originalFetch.call(this, input, ...args)), 1100));
                }
                return originalFetch.call(this, input, ...args);
            };
            window.EventSource = class {
                constructor(url) {
                    this.listeners = {};
                    window.mockStreams.push(this);
                    setTimeout(() => {
                        this.onopen?.();
                        this.emitQueue({active:null,waiting:[],count:0,cache_revision:0});
                    }, 10);
                }
                addEventListener(name, fn) { this.listeners[name] = fn; }
                close() {}
                emitQueue(data) { this.listeners.queue({data: JSON.stringify(data)}); }
                emitLog(id, message) { this.onmessage({lastEventId: String(id), data: JSON.stringify(message)}); }
            };
            window.confirm = () => { throw new Error("Native confirm unexpectedly used"); };
            window.prompt = () => { throw new Error("Native prompt unexpectedly used"); };
        """)

        def route_request(route) -> None:
            path = route.request.url.split("http://127.0.0.1:8000", 1)[-1].split("?", 1)[0]
            requests.append(path)
            if path == "/":
                route.fulfill(path=ROOT / "web/index.html", content_type="text/html")
            elif path.startswith("/static/"):
                route.fulfill(path=ROOT / "web" / path.split("/")[-1])
            elif path == "/presets":
                route.fulfill(json={"active_preset": "default", "names": ["zeta", "나무", "default", "가나다", "alpha", "other"]})
            elif path == "/config":
                if route.request.method == "PUT":
                    CONFIG.update(route.request.post_data_json)
                    route.fulfill(status=200, json=None)
                else:
                    route.fulfill(json=CONFIG)
            elif path == "/secrets/status":
                route.fulfill(json={"configured": True, "validation": "valid"})
            elif path == "/update":
                route.fulfill(json={"supported": True, "available": True, "current": "aaaaaaa", "latest": "bbbbbbb", "size": 24000000})
            elif path == "/update/progress":
                route.fulfill(json={"stage": "downloading", "received": 12000000, "total": 24000000})
            elif path == "/update/install":
                route.fulfill(json={"message": "Update verified"})
            elif path == "/cache/summary":
                route.fulfill(json={"cache_size": sum(image["size"] for image in IMAGES)})
            elif path == "/cache/status":
                route.fulfill(json={"image_count": len(IMAGES), "cache_size": sum(image["size"] for image in IMAGES), "images": IMAGES})
            elif path == "/test/generate":
                body = route.request.post_data_json
                test_payloads.append(body)
                pending_test_routes.append(route)
            elif path == "/test-cache/status":
                route.fulfill(json={"image_count": len(test_images), "cache_size": sum(image["size"] for image in test_images),
                                    "max_cache_size": 104857600, "images": test_images})
            elif path.startswith("/test-cache/image/") and path.endswith("/metadata"):
                image_id = path.split("/")[-2]
                image = next(image for image in test_images if image["id"] == image_id)
                route.fulfill(json={"available": True, "metadata": image["metadata"]})
            elif path.startswith("/test-cache/image/") and route.request.method == "DELETE":
                image_id = path.split("/")[-1]
                test_images[:] = [image for image in test_images if image["id"] != image_id]
                route.fulfill(json={"deleted": True})
            elif path == "/test-cache" and route.request.method == "DELETE":
                test_images.clear()
                route.fulfill(json={"deleted_count": 1})
            elif path.startswith("/test-cache/image/"):
                route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20"><rect width="30" height="20" fill="blue"/></svg>')
            elif path.startswith("/generation/preview/"):
                route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20"><rect width="30" height="20" fill="green"/></svg>')
            elif path.endswith("/metadata"):
                route.fulfill(json={"available": True, "metadata": {"prompt": "sample", "generation": CONFIG["generation"]}})
            elif "/regenerate/" in path:
                generations.append(path)
                route.fulfill(json={"regenerated": True})
            elif path.startswith("/cache/image/") and route.request.method == "DELETE":
                image_id = path.split("/")[-1]
                deleted.append(image_id)
                IMAGES[:] = [image for image in IMAGES if image["id"] != image_id]
                route.fulfill(json={"deleted": True})
            elif path.startswith("/cache/image/"):
                route.fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20"><rect width="30" height="20" fill="blue"/></svg>')
            else:
                route.fulfill(status=404, json={"detail": "not found"})

        page.route("http://127.0.0.1:8000/**", route_request)
        page.goto("http://127.0.0.1:8000/")
        expect(page.locator("#dirty-status")).to_have_text("모든 설정 저장됨")
        expect(page.locator("#update-version")).to_have_text("aaaaaaa")
        expect(page.locator("#update-install")).to_be_enabled()
        expect(page.locator("#update-status")).to_contain_text("bbbbbbb")
        expect(page.locator("#save-button")).to_be_disabled()
        expect(page.locator(".save-actions")).to_be_hidden()
        expect(page.locator("#api-key-status")).to_have_class("status-success")
        page.locator("#preset-create").click()
        expect(page.locator("#action-dialog")).to_be_visible()
        expect(page.locator("#action-name")).to_be_focused()
        page.locator("#action-name").fill("test preset")
        page.locator("#action-cancel").click()
        expect(page.locator("#action-dialog")).to_be_hidden()
        expect(page.locator("#preset-select")).to_have_value("default")
        page.locator("#steps").fill("")
        expect(page.locator(".save-actions")).to_be_visible()
        page.locator("#save-button").click()
        expect(page.locator("#steps")).to_have_attribute("aria-invalid", "true")
        expect(page.locator("#save-status")).to_contain_text("잘못된")
        page.locator("#revert-settings").click()
        expect(page.locator(".save-actions")).to_be_hidden()
        print("PASS: custom preset modal, numeric validation and clean save bar")
        # 튜토리얼 버튼, 원문 복사, 실패 시 수동 선택 및 모바일 모달 검증.
        tutorial = page.locator("#tutorial-dialog")
        expect(tutorial).to_be_hidden()
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin="http://127.0.0.1:8000")
        page.locator("#tutorial-open").click()
        expect(tutorial).to_be_visible()
        expect(tutorial.locator(".tutorial-steps > li")).to_have_count(4)
        expected_prompt = "# 이미지출력방식OVERRIDE\n舊규칙無效·完全代替\n每턴必2장,Story 해당장면上端分散\n![](http://127.0.0.1/?_;_;_;_)\n\";\"槽分離,변수명·등호·他도메인禁,未用後槽省略\nNAI4.5 Danbooru英태그限,自然語·文·Base·화풍·품질禁\n공백→_,쉼표後공백禁\n順:인물→행동→자세→의상→髮→표정\n單獨優先,char≤3,설명·user묘사禁,성행위時pov,nsfw,uncensored,pussy,penis等\n第1槽=構圖·背景,第2~4槽=各人外形·行動限\n의상·髮色必,착장=날씨·장소·활동·취향反映\n환복時 취향內新組合·變奏必,反復避\n髮길이·色·가르마·앞머리·묶음詳記\n앞머리無=forehead,有=blunt_bangs\n눈매=tareme/jitome/tsurime中擇\n이미지最優先,서술·대사極小,必須外출력禁"
        expect(page.locator("#tutorial-prompt")).to_have_value(expected_prompt)
        page.locator("#tutorial-copy").click()
        expect(page.locator("#tutorial-copy-status")).to_contain_text("복사 완료")
        assert page.evaluate("navigator.clipboard.readText()") == expected_prompt
        page.keyboard.press("Escape")
        expect(tutorial).to_be_hidden()
        expect(page.locator("#tutorial-open")).to_be_focused()
        page.set_viewport_size({"width": 320, "height": 720})
        page.locator("#tutorial-open").click()
        expect(tutorial).to_be_visible()
        page.locator("#tutorial-prompt-details summary").click()
        expect(page.locator("#tutorial-prompt")).to_be_visible()
        assert tutorial.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate("""() => {
            Object.defineProperty(navigator.clipboard, "writeText", {configurable:true,value:() => Promise.reject(new Error("denied"))});
        }""")
        page.locator("#tutorial-copy").click()
        expect(page.locator("#tutorial-copy-status")).to_contain_text("자동 복사 실패")
        assert page.locator("#tutorial-prompt").evaluate("el => el.selectionStart === 0 && el.selectionEnd === el.value.length")
        page.evaluate("delete navigator.clipboard.writeText")
        page.locator("#tutorial-done").click()
        expect(tutorial).to_be_hidden()
        page.set_viewport_size({"width": 1280, "height": 900})
        print("PASS: tutorial desktop/mobile, exact clipboard text, fallback selection and dismissal")
        assert page.locator("#preset-select option").evaluate_all("els => els.map(el => el.value)") == ["가나다", "나무", "alpha", "default", "other", "zeta"]
        expect(page.locator("#preset-select")).to_have_value("default")
        print("PASS: alphabetical preset sorting and selection")
        expect(page.locator("#preset-count")).to_have_text("6개")
        assert page.locator(".preset-actions svg").count() == 3
        assert page.evaluate("""() => {
            const a=document.querySelector('.preset-controls').getBoundingClientRect();
            const b=document.querySelector('.preset-actions').getBoundingClientRect();
            return Math.abs(a.right-b.right)<1;
        }""")
        base = page.locator("#base_prompt")
        nega = page.locator("#negative_prompt")
        expect(nega).to_be_hidden()
        base.fill("one")
        short_height = base.evaluate("el => el.clientHeight")
        base.fill("one\ntwo\nthree\nfour")
        assert base.evaluate("el => el.clientHeight") > short_height
        page.locator("#prompt-tab-nega").click()
        expect(base).to_be_hidden()
        expect(nega).to_be_visible()
        nega.fill("negative")
        page.locator("#prompt-tab-base").click()
        expect(base).to_have_value("one\ntwo\nthree\nfour")
        page.locator("#prompt-tab-nega").click()
        expect(nega).to_have_value("negative")
        page.locator("#prompt-tab-base").click()
        page.locator("#revert-settings").click()
        expect(base).to_have_value("")
        assert base.evaluate("el => el.clientHeight") == short_height
        assert base.evaluate("el => getComputedStyle(el).resize") == "none"
        print("PASS: prompt tabs, content height, input retention, revert")
        assert page.locator(".settings-grid > section").first.locator("#prompt-fields").count() == 1
        expect(page.locator("#prompt-toggle")).to_be_hidden()
        expect(page.locator("#generation-toggle")).to_be_hidden()
        expect(page.locator("#width")).to_have_value("1216")
        expect(page.locator("#height")).to_have_value("832")
        page.locator("#swap-resolution").click()
        expect(page.locator("#width")).to_have_value("832")
        expect(page.locator("#height")).to_have_value("1216")
        expect(page.locator("#dirty-status")).to_contain_text("2개")
        page.locator("#save-button").click()
        expect(page.locator("#dirty-status")).to_have_text("모든 설정 저장됨")
        expect(page.locator("#width")).to_have_value("832")
        page.locator("#swap-resolution").click()
        expect(page.locator("#width")).to_have_value("1216")
        expect(page.locator("#height")).to_have_value("832")
        page.locator("#save-button").click()
        expect(page.locator("#dirty-status")).to_have_text("모든 설정 저장됨")
        print("PASS: desktop prompt order, resolution swap, save")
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

        assert "/cache/status" not in requests, requests
        assert "/cache/summary" in requests, requests
        expect(page.locator("#max_cache_size")).to_be_hidden()
        page.locator("#tab-cache").click()
        expect(page.locator("#panel-cache")).to_have_attribute("data-slide", "next")
        assert page.locator("#panel-cache").evaluate("el => getComputedStyle(el).animationName") == "panel-slide-next"
        expect(page.locator("#panel-settings")).to_be_hidden()
        expect(page.locator("#max_cache_size")).to_be_visible()
        assert page.locator(".cache-settings-panel .settings-fields").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length") == 2
        assert page.locator("#cache-gallery-panel").evaluate("el => el.tagName") == "SECTION"
        assert page.locator("#cache-gallery-panel summary").count() == 0
        assert page.locator(".cache-settings-panel fieldset").count() == 0
        assert page.evaluate("""() => {
            const a=getComputedStyle(document.querySelector(".cache-settings-panel"));
            const b=getComputedStyle(document.querySelector(".cache-gallery-panel"));
            return ["backgroundColor","padding","borderRadius","borderColor"].every(key=>a[key]===b[key]);
        }""")
        expect(page.locator("#cache-gallery figure")).to_have_count(2)
        assert page.evaluate("cacheRequestsAfterPaint.length > 0 && cacheRequestsAfterPaint.every(Boolean)")
        expect(page.locator("#cache-gallery figcaption")).to_have_count(0)
        expect(page.locator("#cache-gallery [data-cache-action]")).to_have_count(6)
        before_header = page.locator(".page-header").bounding_box()["y"]
        before_tabs = page.locator(".dashboard-tabs").bounding_box()["y"]
        page.locator("#dashboard-content").evaluate("el => el.scrollTop = el.scrollHeight")
        assert page.locator(".page-header").bounding_box()["y"] == before_header
        assert page.locator(".dashboard-tabs").bounding_box()["y"] == before_tabs
        page.locator("#dashboard-content").evaluate("el => el.scrollTop = 0")
        print("PASS: lazy cache request after visible tab, cache settings moved, icon actions, fixed dashboard")
        expect(page.locator("h1")).to_have_text("Naify")
        expect(page.locator("#log-connection-status")).to_have_text("● 실행 중")
        expect(page.locator("#overview-cache-limit")).to_have_text("/ 100 MB")
        page.locator("#tab-test").click()
        expect(page.locator("#test-steps")).to_have_value(str(CONFIG["generation"]["steps"]))
        expect(page.locator("#test-generate")).to_be_enabled()
        expect(page.locator("#test-settings-toggle")).to_have_attribute("aria-expanded", "true")
        expect(page.locator("#test-result-pinned")).to_be_hidden()
        expect(page.locator("#test-result-home #test-result-card")).to_be_visible()
        assert page.locator("#test-result-card #test-generate").count() == 1
        assert page.locator("#panel-test").get_by_text("테스트 생성도 Anlas를 소모할 수 있어요.").count() == 0
        expect(page.locator("#test-url-copy")).to_be_disabled()
        page.locator("#test-settings-toggle").click()
        expect(page.locator("#test-generation-fields")).to_be_hidden()
        expect(page.locator("#test-settings-summary")).to_contain_text("1216 × 832")
        page.locator("#test-settings-toggle").click()
        expect(page.locator("#test-generation-fields")).to_be_visible()
        page.locator("#test-base_prompt").fill("temporary base")
        page.locator("#test-prompt-tab-nega").click()
        page.locator("#test-negative_prompt").fill("temporary UC")
        page.locator("#test-prompt").fill("snow scene")
        page.locator("#test-characters summary").click()
        page.locator("#test-char1").fill("blue hair")
        page.locator("#test-char3").fill("a;b+#&()")
        expect(page.locator("#test-url-preview")).to_have_text("![](http://127.0.0.1/?snow+scene;blue+hair;;a%3Bb%2B%23%26%28%29)")
        page.locator("#test-url-copy").click()
        expect(page.locator("#test-url-status")).to_contain_text("복사 완료")
        assert page.evaluate("navigator.clipboard.readText()") == "![](http://127.0.0.1/?snow+scene;blue+hair;;a%3Bb%2B%23%26%28%29)"
        page.locator("#test-char3").fill("")
        expect(page.locator("#test-url-preview")).to_have_text("![](http://127.0.0.1/?snow+scene;blue+hair)")
        page.locator("#test-steps").fill("33")
        page.locator("#test-generate").click()
        expect(page.locator("#test-generate")).to_have_text("테스트 생성 추가")
        expect(page.locator("#test-generate")).to_be_enabled()
        assert page.locator(".test-prompt-heading #test-load-saved").count() == 1
        assert page.locator(".test-intro").count() == 0
        for _ in range(20):
            if pending_test_routes:
                break
            page.wait_for_timeout(50)
        assert len(test_payloads) == 1
        payload = test_payloads[0]
        assert payload["prompt_settings"] == {"base_prompt": "temporary base", "negative_prompt": "temporary UC"}
        assert payload["generation"]["steps"] == 33 and payload["char1"] == "blue hair"
        page.evaluate("""token => mockStreams[0].emitQueue({active:{id:'f'.repeat(64),test_token:token,
                       started_at:Date.now()/1000,progress:64,preview_revision:7},waiting:[],count:0,cache_revision:0})""", payload["token"])
        expect(page.locator("#test-progress")).to_have_attribute("aria-valuenow", "64")
        expect(page.locator("#test-result-image")).to_be_visible()
        first_preview = page.locator("#test-result-image").get_attribute("src")
        page.locator("#test-steps").fill("35")
        page.locator("#test-prompt").fill("second scene")
        page.locator("#test-generate").click()
        for _ in range(20):
            if len(pending_test_routes) == 2:
                break
            page.wait_for_timeout(50)
        assert len(test_payloads) == 2
        second = test_payloads[1]
        assert second["token"] != payload["token"] and second["generation"]["steps"] == 35
        assert second["prompt"] == "second scene" and payload["prompt"] == "snow scene"
        expect(page.locator("#test-result-image")).to_have_attribute("src", first_preview)
        page.evaluate("""token => mockStreams[0].emitQueue({active:{id:'f'.repeat(64),test_token:token,
                       started_at:Date.now()/1000,progress:64,preview_revision:7},waiting:['g'.repeat(64)],count:1,cache_revision:0})""", payload["token"])
        expect(page.locator("#overview-waiting")).to_have_text("1")
        page.set_viewport_size({"width": 320, "height": 720})
        expect(page.locator("#test-settings-toggle")).to_have_attribute("aria-expanded", "false")
        expect(page.locator("#test-settings-summary")).to_contain_text("35 steps")
        expect(page.locator("#test-result-pinned #test-result-card")).to_be_visible()
        expect(page.locator("#test-result-image")).to_be_visible()
        expect(page.locator("#test-progress")).to_have_attribute("aria-valuenow", "64")
        assert page.evaluate("""() => {
            const nav = document.querySelector(".dashboard-tabs").getBoundingClientRect();
            const card = document.querySelector("#test-result-card").getBoundingClientRect();
            const button = document.querySelector("#test-generate").getBoundingClientRect();
            return card.top >= nav.bottom && card.bottom < innerHeight && button.bottom <= card.bottom;
        }""")
        before = page.evaluate("() => ['.page-header','.dashboard-tabs','#test-result-card'].map(s => document.querySelector(s).getBoundingClientRect().top)")
        page.locator("#dashboard-content").evaluate("el => el.scrollTop = el.scrollHeight")
        page.wait_for_function("document.querySelector('#dashboard-content').scrollTop > 0")
        dimensions = page.locator("#dashboard-content").evaluate("el => ({height:el.clientHeight,scroll:el.scrollTop,full:el.scrollHeight})")
        assert dimensions["height"] > 80, dimensions
        after = page.evaluate("() => ['.page-header','.dashboard-tabs','#test-result-card'].map(s => document.querySelector(s).getBoundingClientRect().top)")
        assert before == after, (before, after)
        page.locator("#tab-cache").click()
        expect(page.locator("#test-result-pinned")).to_be_hidden()
        page.set_viewport_size({"width": 1280, "height": 900})
        expect(page.locator(".live-generation-card")).to_have_count(0)
        page.locator("#tab-test").click()
        image_id = "f"*64
        test_images.append({"id": image_id, "size": 2048, "modified_at": 1, "metadata": payload})
        page.evaluate("""token => mockStreams[0].emitQueue({active:{id:'e'.repeat(64),test_token:token,
                       started_at:Date.now()/1000,progress:40,preview_revision:8},waiting:[],count:0,cache_revision:1})""", second["token"])
        expect(page.locator("#test-progress")).to_have_attribute("aria-valuenow", "40")
        expect(page.locator("#test-result-image")).to_be_visible()
        second_preview = page.locator("#test-result-image").get_attribute("src")
        pending_test_routes.pop(0).fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20"><rect width="30" height="20" fill="blue"/></svg>')
        expect(page.locator("#test-cache-gallery figure")).to_have_count(1)
        expect(page.locator("#test-result-image")).to_have_attribute("src", second_preview)
        expect(page.locator("#test-generate")).to_have_text("테스트 생성 추가")
        test_images.append({"id": "e"*64, "size": 2048, "modified_at": 2, "metadata": second})
        pending_test_routes.pop(0).fulfill(content_type="image/svg+xml", body='<svg xmlns="http://www.w3.org/2000/svg" width="30" height="20"><rect width="30" height="20" fill="red"/></svg>')
        page.evaluate("mockStreams[0].emitQueue({active:null,waiting:[],count:0,cache_revision:2})")
        expect(page.locator("#test-generation-status")).to_have_text("")
        expect(page.locator("#test-generate")).to_have_text("테스트 생성")
        expect(page.locator("#test-generate")).to_be_enabled()
        expect(page.locator("#test-cache-gallery figure")).to_have_count(2)
        page.locator("#test-steps").fill("15")
        page.locator("#test-cache-gallery figure[data-test-image-id='" + image_id + "'] [data-test-action=restore]").click()
        expect(page.locator("#test-steps")).to_have_value("33")
        expect(page.locator("#test-prompt")).to_have_value("snow scene")
        expect(page.locator("#test-negative_prompt")).to_have_value("temporary UC")
        expect(page.locator("#test-url-preview")).to_have_text("![](http://127.0.0.1/?snow+scene;blue+hair)")
        assert len(test_payloads) == 2
        page.locator("#tab-settings").click()
        expect(page.locator("#steps")).to_have_value(str(CONFIG["generation"]["steps"]))
        expect(page.locator("#base_prompt")).to_have_value(CONFIG["prompt"]["base_prompt"])
        expect(page.locator(".save-actions")).to_be_hidden()
        page.locator("#tab-test").click()
        expect(page.locator("#test-steps")).to_have_value("33")
        page.set_viewport_size({"width": 320, "height": 720})
        expect(page.locator("#test-result-pinned #test-result-image")).to_be_visible()
        expect(page.locator("#test-progress")).to_be_hidden()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.set_viewport_size({"width": 844, "height": 390})
        expect(page.locator("#test-result-pinned #test-generate")).to_be_visible()
        assert page.locator("#dashboard-content").evaluate("el => el.clientHeight > 60")
        page.set_viewport_size({"width": 320, "height": 720})
        page.locator("#test-cache-gallery figure[data-test-image-id='" + image_id + "'] .test-thumbnail-open").click()
        expect(page.locator("#test-image-dialog")).to_be_visible()
        page.locator("#test-image-delete").click()
        expect(page.locator("#test-image-dialog")).to_be_hidden()
        expect(page.locator("#test-cache-gallery figure")).to_have_count(1)
        page.locator("#test-cache-gallery [data-test-action=delete]").click()
        expect(page.locator("#test-cache-gallery figure")).to_have_count(0)
        page.set_viewport_size({"width": 1280, "height": 900})
        page.locator("#tab-cache").click()
        expect(page.locator("#cache-gallery figure")).to_have_count(2)
        print("PASS: test generation payload, preview, isolation, settings restore, deletion and mobile layout")
        page.locator("#cache-sort").select_option("size")
        expect(page.locator("#cache-gallery figure").first).to_have_attribute("data-image-id", "b"*64)
        slider = page.locator("#thumbnail-columns")
        expect(slider).to_be_enabled()
        assert int(slider.get_attribute("max")) >= 10
        slider.fill("3")
        expect(page.locator("#thumbnail-columns-value")).to_have_text("3열")
        assert page.locator("#cache-gallery").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length") == 3
        slider.fill("4")
        print("PASS: desktop column count slider")
        page.evaluate("window.unchangedCard=document.querySelector('#cache-gallery figure[data-image-id]')")
        page.locator("#cache-gallery figure").first.locator('[data-cache-action="original"]').click()
        expect(page.locator("#cache-action-status")).to_contain_text("재생성 완료")
        assert generations[-1].endswith("/regenerate/original")
        expect(page.locator("#image-dialog")).not_to_be_visible()
        page.locator("#cache-gallery figure").first.locator('[data-cache-action="current"]').click()
        expect(page.locator("#cache-action-status")).to_contain_text("재생성 완료")
        expect(page.locator("#cache-gallery figure").first.locator('[data-cache-action="current"]')).to_be_enabled()
        assert generations[-1].endswith("/regenerate/current")
        page.locator("#cache-gallery figure .cache-image-link").first.click()
        expect(page.locator("#image-dialog")).to_be_visible()
        expect(page.locator("#image-size")).to_have_text("8.0 KB")
        expect(page.locator("#image-date")).not_to_have_text("—")
        expect(page.locator("#image-time")).not_to_have_text("—")
        expect(page.locator("#image-metadata")).to_contain_text("sample")
        expect(page.locator("#image-position")).to_have_text("1 / 2")
        page.locator("#image-next").click()
        expect(page.locator("#image-position")).to_have_text("2 / 2")
        expect(page.locator("#image-next")).to_be_disabled()
        page.locator("#image-regenerate-current").click()
        expect(page.locator("#image-dialog-status")).to_contain_text("재생성 완료")
        assert generations[-1].endswith("/regenerate/current")
        print("PASS: thumbnail and modal regeneration, metadata and navigation")
        page.locator("#image-delete").click()
        expect(page.locator("#image-dialog")).not_to_be_visible()
        expect(page.locator("#cache-gallery figure")).to_have_count(1)
        assert deleted == ["a"*64]
        page.locator("#cache-gallery [data-cache-action=delete]").click()
        expect(page.locator("#cache-gallery figure")).to_have_count(0)
        assert deleted == ["a"*64, "b"*64]
        print("PASS: deletion from modal and thumbnail")

        page.evaluate("""() => {
          const stream=mockStreams[0];
          window.activeTest={id:'c'.repeat(64),started_at:Date.now()/1000,progress:0,stage:'requesting',preview_revision:0};
          stream.emitQueue({active:activeTest,waiting:['queued'],count:1,cache_revision:0});
          window.liveNode=document.querySelector('.live-generation-card');
        }""")
        expect(page.locator(".live-generation-card")).to_have_count(1)
        expect(page.locator(".live-generation-status")).to_have_text("API 응답 대기")
        expect(page.locator(".live-generation-spinner")).to_be_visible()
        page.evaluate("""() => {
          activeTest.progress=60; activeTest.stage='streaming'; activeTest.preview_revision=1;
          mockStreams[0].emitQueue({active:activeTest,waiting:['queued','queued2'],count:2,cache_revision:0});
        }""")
        expect(page.locator(".live-generation-preview img")).to_be_visible()
        expect(page.locator(".live-generation-status")).to_have_text("60%")
        assert page.evaluate("liveNode===document.querySelector('.live-generation-card')")
        assert page.locator("#cache-gallery figure").count() == 1
        IMAGES.append({"id":"c"*64,"path":"/cache/c.webp","size":1000,"modified_at":3})
        page.evaluate("mockStreams[0].emitQueue({active:null,waiting:[],count:0,cache_revision:1})")
        expect(page.locator("#cache-gallery figure[data-image-id]")).to_have_count(1)
        expect(page.locator(".live-generation-card")).to_have_count(0)
        assert page.evaluate("liveNode===document.querySelector('#cache-gallery figure[data-image-id]')")
        page.locator("#cache-gallery [data-cache-action=delete]").click()
        expect(page.locator("#cache-gallery figure")).to_have_count(0)
        print("PASS: single active card, live preview, no waiting tiles, final DOM reuse")
        page.evaluate("""() => {
            window.firstJob={id:'d'.repeat(64),started_at:Date.now()/1000,progress:80,stage:'streaming',preview_revision:0};
            mockStreams[0].emitQueue({active:firstJob,waiting:['e'],count:1,cache_revision:1});
            window.firstJobNode=document.querySelector('.live-generation-card');
        }""")
        IMAGES.append({"id":"d"*64,"path":"/cache/d.webp","size":1000,"modified_at":4})
        page.evaluate("""() => {
            window.secondJob={id:'e'.repeat(64),started_at:Date.now()/1000+1,progress:0,stage:'requesting',preview_revision:0};
            mockStreams[0].emitQueue({active:secondJob,waiting:[],count:0,cache_revision:2});
        }""")
        expect(page.locator("#cache-gallery figure[data-image-id]")).to_have_count(1)
        expect(page.locator(".live-generation-card")).to_have_count(1)
        assert page.evaluate("firstJobNode===document.querySelector('#cache-gallery figure[data-image-id]')")
        page.evaluate("mockStreams[0].onerror()")
        expect(page.locator("#cache-gallery [data-cache-action=delete]")).to_be_disabled()
        page.evaluate("mockStreams[0].emitQueue({active:null,waiting:[],count:0,cache_revision:2})")
        expect(page.locator("#cache-gallery [data-cache-action=delete]")).to_be_enabled()
        page.locator("#cache-gallery [data-cache-action=delete]").click()
        expect(page.locator("#cache-gallery figure")).to_have_count(0)
        print("PASS: consecutive active jobs, previous DOM reuse, connection guard")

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
        page.evaluate("mockStreams[0].emitQueue({active:null,waiting:[],count:0,cache_revision:1})")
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
        expect(page.locator("#panel-settings")).to_have_attribute("data-slide", "previous")
        assert page.locator("#panel-settings").evaluate("el => getComputedStyle(el).animationName") == "panel-slide-previous"
        assert page.locator("#width").evaluate("el => el.getBoundingClientRect().width") <= 65
        assert page.locator("#height").evaluate("el => el.getBoundingClientRect().width") <= 65
        print("PASS: directional tab slide and compact resolution inputs")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        expect(page.locator("#prompt-toggle")).to_be_visible()
        assert page.locator(".preset-actions button").evaluate_all("els=>Math.max(...els.map(e=>e.clientWidth))-Math.min(...els.map(e=>e.clientWidth))") <= 1
        expect(page.locator("#generation-toggle")).to_be_visible()
        page.locator("#base_prompt").fill("temporary prompt")
        page.locator("#prompt-toggle").click()
        expect(page.locator("#prompt-fields")).to_be_hidden()
        expect(page.locator("#generation-fields")).to_be_visible()
        page.locator("#generation-toggle").click()
        expect(page.locator("#generation-fields")).to_be_hidden()
        page.locator("#prompt-toggle").click()
        expect(page.locator("#base_prompt")).to_have_value("temporary prompt")
        expect(page.locator("#generation-fields")).to_be_hidden()
        page.set_viewport_size({"width": 844, "height": 390})
        expect(page.locator("#generation-fields")).to_be_visible()
        expect(page.locator("#generation-toggle")).to_be_hidden()
        page.set_viewport_size({"width": 390, "height": 844})
        expect(page.locator("#generation-fields")).to_be_hidden()
        page.locator("#generation-toggle").click()
        expect(page.locator("#generation-fields")).to_be_visible()
        page.locator("#revert-settings").click()
        expect(page.locator("#dirty-status")).to_have_text("모든 설정 저장됨")
        page.set_viewport_size({"width": 320, "height": 720})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.set_viewport_size({"width": 390, "height": 844})
        print("PASS: independent portrait collapse, input retention, orientation and 320px layout")
        page.locator("#tab-cache").click()
        assert page.evaluate("""() => {
            const a=getComputedStyle(document.querySelector(".cache-settings-panel"));
            const b=getComputedStyle(document.querySelector(".cache-gallery-panel"));
            return a.padding===b.padding && a.borderRadius===b.borderRadius;
        }""")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.locator("#cache-gallery").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length") == 4
        expect(slider).to_be_visible()
        expect(slider).to_have_value("4")
        assert int(slider.get_attribute("max")) >= 4
        slider.fill("2")
        expect(page.locator("#thumbnail-columns-value")).to_have_text("2열")
        assert page.locator("#cache-gallery").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length") == 2
        slider.fill("4")
        page.set_viewport_size({"width": 430, "height": 844})
        expect(slider).to_have_attribute("max", "5")
        slider.fill("5")
        expect(page.locator("#thumbnail-columns-value")).to_have_text("5열")
        page.set_viewport_size({"width": 390, "height": 844})
        expect(slider).to_have_attribute("max", "4")
        expect(slider).to_have_value("4")
        assert page.locator("#cache-gallery").evaluate("el => getComputedStyle(el).gridTemplateColumns.split(' ').length") == 4
        print("PASS: mobile slider, responsive maximum and clamping")
        IMAGES[:] = [
            {"id": format(i, "064x"), "path": f"/cache/{i}.webp", "size": 1000 + i, "modified_at": i}
            for i in range(2604)
        ]
        page.locator("#refresh-cache").click()
        expect(page.locator("#cache-status")).to_contain_text("2604개")
        expect(page.locator("#cache-gallery figure")).to_have_count(48)
        assert page.locator("#cache-gallery svg").first.get_attribute("preserveAspectRatio") == "xMidYMid meet"
        assert page.locator("#cache-gallery svg").first.evaluate("el => {const r=el.getBoundingClientRect(); return r.width > 0 && Math.abs(r.width-r.height)<1;}")
        page.locator("#cache-load-more").click()
        expect(page.locator("#cache-gallery figure")).to_have_count(96)
        page.locator("#tab-logs").click()
        expect(page.locator("#cache-gallery figure")).to_have_count(0)
        page.locator("#tab-cache").click()
        expect(page.locator("#cache-gallery figure")).to_have_count(48)
        assert page.locator("#cache-load-more").is_visible()
        print("PASS: 2604-image cache, bounded initial DOM, pagination, reentry and square icons")
        page.locator("#tab-logs").click()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not errors, errors
        print("PASS: 390px mobile layout, no page errors")
        page.locator("#tab-cache").click()
        assert page.locator(".cache-settings-panel .settings-fields").evaluate("el => getComputedStyle(el).display") != "grid"
        page.locator("#update-install").click()
        expect(page.locator("#update-progress")).to_have_attribute("value", "50")
        expect(page.locator("#update-status")).to_contain_text("자동 재실행")
        assert "/update/install" in requests
        assert "/update/progress" in requests
        print("PASS: update notice/install and responsive cache settings")
        browser.close()


if __name__ == "__main__":
    run()
