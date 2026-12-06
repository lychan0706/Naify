// 01. 공통 도우미 및 설정 입력.
/** ID에 해당하는 입력 또는 DOM 요소 반환. */
function getInput(id) {
    const element = document.getElementById(id);
    return element;
}

// 서버와 동일한 해상도 제한 및 마지막 변경 축.
const MIN_RESOLUTION = 512;
const MAX_RESOLUTION = 3008;
const RESOLUTION_STEP = 64;
const MAX_RESOLUTION_SUM = 3520;
let lastEditedDimension = "height";

/** 두 변의 64픽셀 단위 및 합계 제한 보정. */
function normalizeResolutionFields(prefix, preferred, commit = false) {
    const width = getInput(prefix + "width");
    const height = getInput(prefix + "height");
    const fields = [width, height];
    const values = fields.map(field => field.valueAsNumber);
    if (values.some(value => !Number.isFinite(value))) {
        const valid = false;
        return valid;
    }
    const normalize = value => {
        const normalized = Math.min(MAX_RESOLUTION, Math.max(MIN_RESOLUTION,
            Math.floor((value + RESOLUTION_STEP / 2) / RESOLUTION_STEP) * RESOLUTION_STEP));
        return normalized;
    };
    if (!commit && values.some(value => value !== normalize(value))) {
        const valid = false;
        return valid;
    }
    let [w, h] = values.map(normalize);
    if (w + h > MAX_RESOLUTION_SUM) {
        if (preferred === "width") h = MAX_RESOLUTION_SUM - w;
        else w = MAX_RESOLUTION_SUM - h;
    }
    width.value = w;
    height.value = h;
    for (const field of fields) field.removeAttribute("aria-invalid");
    const valid = true;

    return valid;
}

/** 생성 설정 및 테스트 설정의 공통 해상도 입력 이벤트 연결. */
function initializeResolutionControls(prefix, onDimension, sync) {
    for (const dimension of ["width", "height"]) {
        const field = getInput(prefix + dimension);
        const update = commit => {
            onDimension(dimension);
            normalizeResolutionFields(prefix, dimension, commit);
            sync();
        };
        field.addEventListener("input", () => update(false));
        field.addEventListener("change", () => update(true));
        field.addEventListener("blur", () => {
            if (field.value !== "" && !field.validity.valid) update(true);
        });
        field.addEventListener("keydown", event => {
            if (event.key === "Enter") update(true);
        });
    }
}

// 작업 결과 메시지의 자동 숨김 타이머.
const statusTimers = new WeakMap();

/** 지정 시간 동안 작업 결과 표시. */
function showTemporaryStatus(element, message, delay = 4000) {
    clearTimeout(statusTimers.get(element));
    setStatus(element, message, /실패|오류|못했습니다|잘못된/.test(message) ? "error" : /완료|저장됨|변경되었|취소했습니다|복사했습니다/.test(message) ? "success" : "neutral");
    const timer = setTimeout(() => {
        if (element.textContent === message) element.textContent = "";
        statusTimers.delete(element);
        if (element.id === "save-status") syncDirtyState();
    }, delay);
    statusTimers.set(element, timer);
    if (element.id === "save-status") syncDirtyState();
}

/** 메시지의 의미에 따른 상태 색상 동기화. */
function setStatus(element, message, kind = "neutral") {
    element.textContent = message;
    for (const type of ["success", "warning", "error"]) {
        element.classList.toggle("status-" + type, kind === type);
    }
}

/** 공통 확인 및 이름 입력 모달 결과 대기. */
async function askAction(title, description, options = {}) {
    const dialog = getInput("action-dialog");
    if (dialog.open) {
        const cancelled = null;
        return cancelled;
    }
    const input = getInput("action-name");
    input.setCustomValidity("");
    const confirmButton = getInput("action-confirm");
    const hasName = typeof options.name === "string";
    const hasPresets = Array.isArray(options.presets);
    const presetSelect = getInput("action-preset");
    getInput("action-preset-field").hidden = !hasPresets;
    presetSelect.disabled = !hasPresets;
    presetSelect.required = hasPresets;
    presetSelect.replaceChildren();
    if (hasPresets) {
        for (const name of options.presets) presetSelect.add(new Option(name, name));
        if (options.presets.includes(options.selectedPreset)) presetSelect.value = options.selectedPreset;
    }
    getInput("action-dialog-title").textContent = title;
    getInput("action-description").textContent = description;
    getInput("action-name-field").hidden = !hasName;
    input.disabled = !hasName;
    input.required = hasName;
    input.value = options.name ?? "";
    getInput("action-include-favorites").hidden = options.favorites !== true;
    confirmButton.textContent = options.confirm ?? "확인";
    confirmButton.classList.toggle("danger-button", options.danger === true);
    dialog.returnValue = "";
    const result = await new Promise(resolve => {
        dialog.addEventListener("close", () => {
            resolve(dialog.returnValue === "include-favorites" ? "include-favorites" :
                dialog.returnValue === "confirmed" ? (hasName ? input.value.trim() : hasPresets ? presetSelect.value : true) : null);
        }, {once:true});
        dialog.showModal();
        if (hasName) {
            input.focus();
            input.select();
        } else if (hasPresets) {
            presetSelect.focus();
        } else {
            getInput("action-cancel").focus();
        }
    });

    return result;
}

/** 공통 모달 제출 및 닫기 연결. */
function initializeActionDialog() {
    const dialog = getInput("action-dialog");
    const input = getInput("action-name");
    getInput("action-form").addEventListener("submit", event => {
        event.preventDefault();
        if (!input.disabled && !input.value.trim()) {
            input.setCustomValidity("프리셋 이름을 입력하세요.");
            input.reportValidity();
            return;
        }
        dialog.close("confirmed");
    });
    getInput("action-include-favorites").addEventListener("click", () => dialog.close("include-favorites"));
    input.addEventListener("input", () => input.setCustomValidity(""));
    for (const id of ["action-cancel", "action-close"]) {
        getInput(id).addEventListener("click", () => dialog.close("cancelled"));
    }
    dialog.addEventListener("cancel", () => { dialog.returnValue = "cancelled"; });
}

/** 모달 바깥에서 시작하고 끝난 포인터 클릭의 공통 취소 처리. */
function initializeDialogDismissal() {
    let outsideDialog = null;
    const isOutside = (event, dialog) => {
        const bounds = dialog.getBoundingClientRect();
        const outside = event.target === dialog && (
            event.clientX < bounds.left || event.clientX > bounds.right ||
            event.clientY < bounds.top || event.clientY > bounds.bottom
        );

        return outside;
    };
    document.addEventListener("pointerdown", event => {
        const dialog = event.target;
        outsideDialog = event.button === 0 && dialog instanceof HTMLDialogElement &&
            dialog.open && isOutside(event, dialog) ? dialog : null;
    });
    document.addEventListener("pointercancel", () => { outsideDialog = null; });
    document.addEventListener("click", event => {
        const dialog = outsideDialog;
        outsideDialog = null;
        if (!dialog?.open || !isOutside(event, dialog)) return;
        const dismiss = dialog.querySelector("[data-dialog-dismiss]");
        if (dismiss) dismiss.click();
        else dialog.close("cancelled");
    });
}

/** 카드형 튜토리얼의 페이지 이동 및 스와이프 이벤트 연결. */
function initializeTutorial() {
    const dialog = getInput("tutorial-dialog");
    const pages = Array.from(dialog.querySelectorAll("[data-tutorial-page]"));
    const dots = Array.from(dialog.querySelectorAll("[data-tutorial-index]"));
    const scroller = getInput("tutorial-pages");
    tutorialPromptTemplate = getInput("tutorial-prompt").value;
    applyImageOrigin();
    const next = getInput("tutorial-next");
    const prev = getInput("tutorial-prev");
    const done = getInput("tutorial-done");
    let page = 0;
    let touchStart = null;
    const showPage = (index, animate = true) => {
        const target = Math.max(0, Math.min(pages.length - 1, index));
        const direction = target - page;
        page = target;
        pages.forEach((card, i) => {
            card.hidden = i !== page;
            card.removeAttribute("data-slide");
            if (i === page && animate && direction !== 0) card.dataset.slide = direction > 0 ? "next" : "previous";
        });
        dots.forEach((dot, i) => {
            if (i === page) dot.setAttribute("aria-current", "step");
            else dot.removeAttribute("aria-current");
        });
        getInput("tutorial-counter").textContent = (page + 1) + " / " + pages.length;
        prev.disabled = page === 0;
        next.hidden = page === pages.length - 1;
        done.hidden = page !== pages.length - 1;
        scroller.scrollTop = 0;
    };
    getInput("tutorial-open").addEventListener("click", () => {
        if (dialog.open) return;
        showPage(0, false);
        dialog.showModal();
        scroller.scrollTop = 0;
    });
    for (const id of ["tutorial-close", "tutorial-done"]) {
        getInput(id).addEventListener("click", () => dialog.close());
    }
    prev.addEventListener("click", () => showPage(page - 1));
    next.addEventListener("click", () => showPage(page + 1));
    dots.forEach((dot, index) => dot.addEventListener("click", () => showPage(index)));
    dialog.addEventListener("keydown", event => {
        if (event.target.closest("textarea, input, select, [contenteditable]")) return;
        if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
            event.preventDefault();
            showPage(page + (event.key === "ArrowRight" ? 1 : -1));
        }
    });
    scroller.addEventListener("touchstart", event => {
        if (event.touches.length !== 1 || event.target.closest("button, textarea, details")) {
            touchStart = null;
            return;
        }
        touchStart = {x: event.touches[0].clientX, y: event.touches[0].clientY};
    }, {passive: true});
    scroller.addEventListener("touchcancel", () => { touchStart = null; }, {passive: true});
    scroller.addEventListener("touchend", event => {
        if (!touchStart || !event.changedTouches.length) return;
        const dx = event.changedTouches[0].clientX - touchStart.x;
        const dy = event.changedTouches[0].clientY - touchStart.y;
        touchStart = null;
        if (Math.abs(dx) > 65 && Math.abs(dx) > Math.abs(dy) * 1.5) showPage(page + (dx < 0 ? 1 : -1));
    }, {passive: true});
    const copy = getInput("tutorial-copy");
    getInput("tutorial-prompt").addEventListener("copy", () => {
        if (onboardingStep === "integration") setTimeout(() => {
            if (onboardingStep === "integration") showOnboardingStep("finish");
        }, 0);
    });
    copy.addEventListener("click", async () => {
        const prompt = getInput("tutorial-prompt");
        const status = getInput("tutorial-copy-status");
        copy.disabled = true;
        try {
            await navigator.clipboard.writeText(prompt.value);
            if (onboardingStep === "integration") showOnboardingStep("finish");
        } catch (error) {
            getInput("tutorial-prompt-details").open = true;
            prompt.focus();
            prompt.select();
            showTemporaryStatus(status, "자동 복사 실패. 선택된 프롬프트를 직접 복사해 주세요.");
        } finally {
            copy.disabled = false;
        }
    });
}

// 실전 튜토리얼은 기존 설정 화면의 입력과 저장 경로를 사용한다.
const onboardingSteps = {
    key: "1. NovelAI API 키 등록",
    prompt: "2. 프롬프트 설정",
    integration: "3. 크랙 연동",
    finish: "이 탭을 닫지 마세요!"
};
const onboardingStorageKey = "naify.onboarding.seen";
let onboardingStep = null;
let onboardingTarget = null;
let onboardingPromptDraft = null;
let onboardingFrame = 0;
const onboardingInert = new Set();
let apiKeyValidation = null;

function positionOnboarding() {
    const popup = getInput("onboarding-popup");
    const outline = getInput("onboarding-outline");
    const [topShade, leftShade, rightShade, bottomShade] =
        getInput("onboarding").querySelectorAll(".onboarding-shade span");
    const width = document.documentElement.clientWidth;
    const height = window.innerHeight;
    const bounds = onboardingTarget?.getBoundingClientRect();
    const scrollBounds = getInput("dashboard-content").getBoundingClientRect();
    const left = bounds ? Math.max(0, bounds.left - 4) : 0;
    const right = bounds ? Math.min(width, bounds.right + 4) : 0;
    const top = bounds ? Math.max(scrollBounds.top, Math.min(scrollBounds.bottom, bounds.top - 4)) : 0;
    const bottom = bounds ? Math.max(top, Math.min(scrollBounds.bottom, bounds.bottom + 4)) : 0;
    const setRect = (element, x, y, w, h) => {
        Object.assign(element.style, {left: x + "px", top: y + "px", width: w + "px", height: h + "px"});
    };

    setRect(topShade, 0, 0, width, top);
    setRect(leftShade, 0, top, left, bottom - top);
    setRect(rightShade, right, top, width - right, bottom - top);
    setRect(bottomShade, 0, bottom, width, Math.max(0, height - bottom));
    outline.hidden = !bounds || bottom === top;
    setRect(outline, left, top, Math.max(0, right - left), bottom - top);

    popup.toggleAttribute("data-centered", !bounds);
    if (!bounds) {
        popup.style.removeProperty("left");
        popup.style.removeProperty("top");
        popup.style.removeProperty("max-height");
        return;
    }

    const gap = 14;
    const spaceAbove = top - gap;
    const spaceBelow = height - bottom - gap;
    const below = spaceBelow >= popup.scrollHeight + 12 || spaceBelow >= spaceAbove;
    const maxHeight = Math.max(80, (below ? spaceBelow : spaceAbove) - 12);
    popup.style.maxHeight = maxHeight + "px";
    popup.toggleAttribute("data-limited", popup.scrollHeight > popup.clientHeight + 1);
    const anchorX = (left + right) / 2;
    const x = Math.max(12, Math.min(width - popup.offsetWidth - 12, anchorX - popup.offsetWidth / 2));
    const y = below ? bottom + gap : Math.max(12, top - popup.offsetHeight - gap);
    popup.dataset.side = below ? "below" : "above";
    popup.style.setProperty("--arrow-left", Math.max(12, Math.min(popup.offsetWidth - 12, anchorX - x)) + "px");
    popup.style.left = x + "px";
    popup.style.top = y + "px";
}

function queueOnboardingPosition() {
    if (!onboardingStep || onboardingFrame) return;
    onboardingFrame = requestAnimationFrame(() => {
        onboardingFrame = 0;
        if (onboardingStep) positionOnboarding();
    });
}

const onboardingResize = new ResizeObserver(queueOnboardingPosition);

function releaseOnboardingBackground() {
    for (const element of onboardingInert) element.inert = false;
    onboardingInert.clear();
}

function restrictOnboardingBackground(root) {
    // 오버레이와 강조 영역으로 이어지는 조상만 남겨 실제 입력과 키보드 조작을 허용.
    for (let element = onboardingTarget || root; element !== document.body; element = element.parentElement) {
        for (const sibling of element.parentElement.children) {
            if (sibling === element || sibling === root || sibling.inert) continue;
            sibling.inert = true;
            onboardingInert.add(sibling);
        }
    }
}

function showOnboardingStep(step) {
    releaseOnboardingBackground();
    onboardingStep = step;
    const root = getInput("onboarding");
    const popup = getInput("onboarding-popup");
    onboardingResize.disconnect();
    onboardingTarget = null;
    root.hidden = false;
    for (const content of root.querySelectorAll("[data-onboarding-step]")) {
        content.hidden = content.dataset.onboardingStep !== step;
    }
    getInput("onboarding-title").textContent = onboardingSteps[step];
    getInput("onboarding-stop").hidden = step === "finish";
    popup.toggleAttribute("data-finish", step === "finish");
    popup.scrollTop = 0;

    if (step === "key") {
        selectTab("settings");
        const key = getInput("api-key");
        key.closest("details").open = true;
        onboardingTarget = key.closest(".api-key-panel-content");
        getInput("onboarding-keep-key").hidden = apiKeyValidation !== "valid";
    } else if (step === "prompt") {
        selectTab("settings");
        collapsedSettings.delete("prompt");
        syncSettingsCollapse();
        onboardingTarget = getInput("prompt-fields");
        selectPromptTab("base");
        onboardingPromptDraft = ["base_prompt", "negative_prompt"].map(id => getInput(id).value);
        getInput("onboarding-save-status").textContent = "";
        syncOnboardingSettings();
    } else if (step === "integration") {
        getInput("tutorial-copy-status").textContent = "";
        getInput("tutorial-prompt-details").open = false;
    }

    if (onboardingTarget) {
        onboardingTarget.scrollIntoView({block: "center", behavior: "instant"});
        onboardingResize.observe(onboardingTarget);
    }
    restrictOnboardingBackground(root);
    onboardingResize.observe(popup);
    onboardingResize.observe(getInput("dashboard-content"));
    positionOnboarding();
    getInput("onboarding-title").focus({preventScroll: true});
}

function syncOnboardingSettings() {
    if (onboardingStep !== "prompt") return;
    getInput("onboarding-save").disabled = getInput("save-button").disabled;
    getInput("onboarding-preset").disabled = !settingsReady || settingsBusy;
    getInput("onboarding-keep-settings").disabled = !settingsReady || settingsBusy;
}

function closeOnboarding() {
    onboardingStep = null;
    onboardingTarget = null;
    onboardingResize.disconnect();
    releaseOnboardingBackground();
    getInput("onboarding").hidden = true;
    try {
        localStorage.setItem(onboardingStorageKey, "1");
    } catch {
        // 저장소 접근이 제한된 브라우저에서도 닫기 지원.
    }
    getInput("faq-open").focus({preventScroll: true});
}

function initializeOnboarding() {
    const faq = getInput("faq-dialog");
    getInput("faq-open").addEventListener("click", () => faq.showModal());
    getInput("faq-close").addEventListener("click", () => faq.close());
    getInput("onboarding-start").addEventListener("click", () => {
        faq.close();
        showOnboardingStep("key");
    });
    getInput("onboarding-stop").addEventListener("click", closeOnboarding);
    getInput("onboarding-finish").addEventListener("click", closeOnboarding);
    getInput("onboarding-keep-key").addEventListener("click", () => showOnboardingStep("prompt"));
    getInput("onboarding-save").addEventListener("click", () => saveConfig(getInput("onboarding-save-status")));
    getInput("onboarding-keep-settings").addEventListener("click", () => {
        ["base_prompt", "negative_prompt"].forEach((id, index) => {
            getInput(id).value = onboardingPromptDraft[index];
        });
        resizeVisiblePrompt();
        syncDirtyState();
        showOnboardingStep("integration");
    });
    getInput("onboarding-preset").addEventListener("click", () => {
        getInput("base_prompt").value = "clean lineart, detailed background";
        getInput("negative_prompt").value = "blurry, low quality";
        resizeVisiblePrompt();
        syncDirtyState();
    });
    window.addEventListener("resize", queueOnboardingPosition);
    document.addEventListener("scroll", queueOnboardingPosition, true);
    getInput("dashboard-content").addEventListener("animationend", queueOnboardingPosition);
    document.addEventListener("keydown", event => {
        if (!onboardingStep || event.key !== "Tab") return;
        const selector = "button, a[href], input, textarea, summary, [tabindex]";
        const controls = [onboardingTarget, getInput("onboarding-popup")].filter(Boolean)
            .flatMap(container => Array.from(container.querySelectorAll(selector)))
            .filter(control => control.tabIndex >= 0 && !control.disabled && control.getClientRects().length);
        const current = controls.indexOf(document.activeElement);
        const next = current < 0 ? (event.shiftKey ? controls.length - 1 : 0) :
            (current + (event.shiftKey ? -1 : 1) + controls.length) % controls.length;
        event.preventDefault();
        controls[next]?.focus();
    });
}

/** 서버 오류 응답의 안전한 메시지 추출. */
async function getResponseError(response) {
    const payload = await response.json().catch(() => null);
    const message = typeof payload?.detail === "string"
        ? payload.detail : `HTTP ${response.status}`;

    return message;
}

// 02. 대시보드 및 프리셋 관리.
const TAB_NAMES = ["settings", "cache", "logs", "test"];
let currentTab = "settings";
const DASHBOARD_COLLAPSED_KEY = "naify-dashboard-collapsed";

/** 상단 대시보드 표시 및 접기 버튼의 접근성 상태 반영. */
function setDashboardCollapsed(collapsed) {
    const overview = getInput("dashboard-overview");
    const button = getInput("dashboard-toggle");
    overview.hidden = collapsed;
    button.setAttribute("aria-expanded", String(!collapsed));
    const label = collapsed ? "대시보드 펼치기" : "대시보드 접기";
    button.setAttribute("aria-label", label);
    button.title = label;
}

/** 기본 펼침 상태 및 브라우저 내 사용자 선택 보존. */
function initializeDashboard() {
    let collapsed = false;
    try {
        const saved = localStorage.getItem(DASHBOARD_COLLAPSED_KEY);
        if (saved === "true" || saved === "false") collapsed = saved === "true";
    } catch (error) {
        // 저장소 제한 환경의 기본 표시 유지.
    }
    setDashboardCollapsed(collapsed);
    getInput("dashboard-toggle").addEventListener("click", () => {
        collapsed = !collapsed;
        setDashboardCollapsed(collapsed);
        try {
            localStorage.setItem(DASHBOARD_COLLAPSED_KEY, String(collapsed));
        } catch (error) {
            // 저장소 제한 환경의 현재 화면 설정 유지.
        }
    });
}

/** Manager 연결을 유지하는 화면 내부 탭 전환. */
function selectTab(name, focus = false) {
    const previousIndex = TAB_NAMES.indexOf(currentTab);
    const nextIndex = TAB_NAMES.indexOf(name);
    if (nextIndex < 0) return;
    if (name === currentTab && !focus && name !== "settings") {
        if (name === "logs") acknowledgeImportantLog();
        return;
    }
    const direction = nextIndex - previousIndex;
    currentTab = name;
    getInput("dashboard-content").classList.toggle("cache-scrollbar", name === "cache");
    for (const tab of TAB_NAMES) {
        const selected = tab === name;
        const button = getInput("tab-" + tab);
        button.setAttribute("aria-selected", String(selected));
        button.tabIndex = selected ? 0 : -1;
        const panel = getInput("panel-" + tab);
        if (selected && direction !== 0) {
            panel.dataset.slide = direction > 0 ? "next" : "previous";
        }
        panel.hidden = !selected;
        if (selected && focus) button.focus();
    }
    if (name === "cache") {
        updateCacheColumns();
        syncLiveGeneration();
        loadCacheGallery();
    } else {
        // 숨긴 갤러리의 이전 요청 및 썸네일 DOM 정리.
        cacheGalleryVersion += 1;
        if (previousIndex === TAB_NAMES.indexOf("cache")) resetCacheGallery();
    }
    if (name === "settings") resizeVisiblePrompt();
    if (name === "test") {
        if (!testInitialized) loadSavedTestSettings();
        loadTestCache();
        syncTestControls();
        syncTestProgress();
    } else if (previousIndex === TAB_NAMES.indexOf("test")) {
        testCacheVersion += 1;
        getInput("test-cache-gallery").replaceChildren();
        getInput("test-cache-more").hidden = true;
    }
    syncDirtyState();
    syncTestResultPlacement();
    if (direction !== 0) getInput("dashboard-content").scrollTop = 0;
    if (name === "logs" && !acknowledgeImportantLog() && getInput("log-autoscroll").checked) {
        const output = getInput("server-log-output");
        output.scrollTop = output.scrollHeight;
    }
}

/** 탭 키보드 탐색 및 클릭 이벤트 연결. */
function initializeTabs() {
    for (const name of TAB_NAMES) {
        const button = getInput("tab-" + name);
        button.addEventListener("click", () => selectTab(name));
        button.addEventListener("keydown", event => {
            let index = TAB_NAMES.indexOf(name);
            if (event.key === "ArrowRight") index = (index + 1) % TAB_NAMES.length;
            else if (event.key === "ArrowLeft") index = (index + TAB_NAMES.length - 1) % TAB_NAMES.length;
            else if (event.key === "Home") index = 0;
            else if (event.key === "End") index = TAB_NAMES.length - 1;
            else return;
            event.preventDefault();
            selectTab(TAB_NAMES[index], true);
        });
    }
}

// 세로 화면에서만 독립적인 설정 카드 접기 상태 유지.
const portraitSettingsQuery = window.matchMedia("(orientation: portrait)");
const collapsedSettings = new Set();

/** 화면 방향에 따른 설정 카드 표시 및 접근성 상태 동기화. */
function syncSettingsCollapse() {
    for (const name of ["prompt", "generation"]) {
        const button = getInput(name + "-toggle");
        const collapsed = portraitSettingsQuery.matches && collapsedSettings.has(name);
        getInput(name + "-fields").hidden = collapsed;
        button.setAttribute("aria-expanded", String(!collapsed));
        button.closest(".collapsible-settings-card").classList.toggle("is-collapsed", collapsed);
    }
    resizeVisiblePrompt();
}

/** 모바일 카드 접기 및 화면 방향 전환 이벤트 연결. */
function initializeSettingsCollapse() {
    for (const name of ["prompt", "generation"]) {
        getInput(name + "-toggle").addEventListener("click", () => {
            if (!portraitSettingsQuery.matches) return;
            if (collapsedSettings.has(name)) collapsedSettings.delete(name);
            else collapsedSettings.add(name);
            syncSettingsCollapse();
        });
    }
    portraitSettingsQuery.addEventListener("change", syncSettingsCollapse);
    syncSettingsCollapse();
}

const PROMPT_TABS = ["base", "nega"];
let currentPromptTab = "base";
let promptWidth = 0;

/** 표시 중인 프롬프트의 실제 줄바꿈 높이 반영. */
function resizeVisiblePrompt() {
    const textarea = getInput(currentPromptTab === "base" ? "base_prompt" : "negative_prompt");
    if (!textarea.clientWidth || !textarea.getClientRects().length) return;
    const style = getComputedStyle(textarea);
    const border = (Number.parseFloat(style.borderTopWidth) || 0) + (Number.parseFloat(style.borderBottomWidth) || 0);
    textarea.style.height = "0px";
    textarea.style.height = Math.ceil(textarea.scrollHeight + border) + "px";
}

/** 프롬프트 탭 선택 및 기존 편집값 유지. */
function selectPromptTab(name, focus = false) {
    currentPromptTab = name;
    for (const tab of PROMPT_TABS) {
        const selected = tab === name;
        const button = getInput("prompt-tab-" + tab);
        button.setAttribute("aria-selected", String(selected));
        button.tabIndex = selected ? 0 : -1;
        getInput("prompt-panel-" + tab).hidden = !selected;
        if (selected && focus) button.focus();
    }
    resizeVisiblePrompt();
}

/** 프롬프트 탭 탐색 및 가용 너비 변경 감시. */
function initializePromptTabs() {
    for (const name of PROMPT_TABS) {
        const button = getInput("prompt-tab-" + name);
        button.addEventListener("click", () => selectPromptTab(name));
        button.addEventListener("keydown", event => {
            if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
            event.preventDefault();
            const target = event.key === "Home" ? "base" : event.key === "End" ? "nega"
                : name === "base" ? "nega" : "base";
            selectPromptTab(target, true);
        });
    }
    for (const id of ["base_prompt", "negative_prompt"]) {
        getInput(id).addEventListener("input", resizeVisiblePrompt);
    }
    const observer = new ResizeObserver(entries => {
        const width = entries[0].contentRect.width;
        if (width !== promptWidth) {
            promptWidth = width;
            if (width > 0) resizeVisiblePrompt();
        }
    });
    observer.observe(getInput("prompt-fields"));
}

const SETTING_IDS = [
    "model", "width", "height", "steps", "prompt_guidance", "sampler",
    "prompt_guidance_rescale", "noise_schedule", "base_prompt",
    "negative_prompt", "max_cache_size", "webp_quality"
];
let savedFields = null;
let savedCacheLimit = null;
let savedTestQuality = 90;
let savedDimension = "height";

/** 서버에서 불러온 설정과 현재 입력값의 변경 개수 비교. */
function countChangedFields() {
    const count = savedFields === null ? 0 : SETTING_IDS.filter(
        id => getInput(id).value !== savedFields[id]
    ).length;

    return count;
}

/** 서버 상태와 변경 개수를 반영한 저장 버튼 및 안내 표시. */
function syncDirtyState() {
    const count = countChangedFields();
    const available = settingsReady && !settingsBusy;
    getInput("save-button").disabled = !available || count === 0;
    getInput("revert-settings").disabled = !available || count === 0;
    getInput("reload-settings").hidden = settingsReady || settingsBusy;
    getInput("dirty-status").textContent = settingsBusy ? "설정 동기화 중..."
        : !settingsReady ? "설정 동기화 필요"
        : count ? `저장되지 않은 변경 사항 ${count}개` : "모든 설정 저장됨";
    const bar = getInput("save-button").closest(".save-actions");
    bar.classList.toggle("dirty", count > 0);
    bar.hidden = currentTab === "test" ||
        (settingsReady && !settingsBusy && count === 0 && !getInput("save-status").textContent);
    updateSaveSpace();
    syncOnboardingSettings();
}

/** 하단 저장 영역의 실제 높이에 맞춘 본문 공간 확보. */
function updateSaveSpace() {
    const bar = getInput("save-button").closest(".save-actions");
    const height = bar.hidden ? 0 : bar.offsetHeight + 16;
    document.documentElement.style.setProperty("--save-space", height + "px");
}

/** 저장된 입력값 복원 및 변경 상태 초기화. */
function revertSettings() {
    if (!settingsReady || settingsBusy || savedFields === null) return;
    for (const id of SETTING_IDS) {
        getInput(id).value = savedFields[id];
        getInput(id).removeAttribute("aria-invalid");
    }
    lastEditedDimension = savedDimension;
    resizeVisiblePrompt();
    getInput("save-status").textContent = "";
    syncDirtyState();
}

let activePreset = null;
let presetCount = 0;
let settingsBusy = false;
let settingsReady = false;
let presetsReady = false;

/** 프리셋 전환과 설정 저장의 동시 실행 방지. */
function setSettingsBusy(busy) {
    settingsBusy = busy;
    for (const id of ["preset-select", "preset-create", "preset-rename"]) {
        getInput(id).disabled = busy || !presetsReady;
    }
    getInput("preset-delete").disabled = busy || !presetsReady || presetCount <= 1;
    for (const id of SETTING_IDS) getInput(id).disabled = busy || !settingsReady;
    getInput("swap-resolution").disabled = busy || !settingsReady;
    syncDirtyState();
    syncTestControls();
}

/** 너비와 높이 입력값 및 해상도 보정 우선 축 반전. */
function swapResolution() {
    if (settingsBusy || !settingsReady) return;
    const width = getInput("width");
    const height = getInput("height");
    if (width.value === height.value) return;
    const originalWidth = width.value;
    width.value = height.value;
    height.value = originalWidth;
    lastEditedDimension = lastEditedDimension === "width" ? "height" : "width";
    normalizeResolutionFields("", lastEditedDimension, true);
    syncDirtyState();
}

/** 활성 프리셋 및 전체 목록 조회. */
async function loadPresets() {
    const response = await fetch("/presets");
    if (!response.ok) throw new Error(`프리셋 조회 실패: HTTP ${response.status}`);
    const data = await response.json();
    if (!Array.isArray(data?.names) || !data.names.every(name => typeof name === "string")
        || !data.names.includes(data.active_preset)) {
        throw new Error("잘못된 프리셋 응답");
    }
    activePreset = data.active_preset;
    const select = getInput("preset-select");
    select.replaceChildren();
    const sortedNames = [...data.names].sort((a, b) => a.localeCompare(b, "ko", {
        sensitivity: "variant", numeric: false
    }));
    for (const name of sortedNames) {
        select.add(new Option(name, name));
    }
    select.value = activePreset;
    presetCount = data.names.length;
    getInput("preset-count").textContent = presetCount + "개";
    presetsReady = true;
    setSettingsBusy(settingsBusy);
}

/** 프리셋 관리 요청 및 JSON 결과 반환. */
async function presetRequest(url, method, body = null) {
    const response = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json", "X-Naify-Action": "manage-preset" },
        ...(body === null ? {} : { body: JSON.stringify(body) })
    });
    if (!response.ok) {
        throw new Error(await getResponseError(response));
    }
    const result = await response.json();
    return result;
}

/** 프리셋 생성, 전환, 이름 변경 및 삭제. */
async function managePreset(action) {
    if (settingsBusy || !presetsReady) return;
    const select = getInput("preset-select");
    const target = select.value;
    if (action === "activate" && target === activePreset) return;
    setSettingsBusy(true);
    const status = getInput("preset-status");
    let committed = false;
    try {
        // 편집 내용 유실에 대한 안내와 작업 확인의 통합.
        const dirty = countChangedFields() > 0;
        const warning = dirty ? "\n저장되지 않은 변경 사항은 버려집니다." : "";
        let name = null;
        let confirmed = true;
        if (action === "create" || action === "rename") {
            name = await askAction(action === "create" ? "새 프리셋" : "프리셋 이름 변경",
                "프리셋 이름을 입력하세요." + warning,
                {name: action === "rename" ? activePreset : "", confirm: action === "create" ? "생성" : "변경"});
            confirmed = name !== null;
        } else if (action === "delete") {
            confirmed = await askAction("프리셋 삭제", "'" + activePreset + "' 프리셋을 삭제하시겠습니까?" + warning,
                {danger:true, confirm:"삭제"});
        } else if (dirty) {
            confirmed = await askAction("프리셋 변경", "저장되지 않은 변경 사항을 버리고 전환할까요?", {confirm:"전환"});
        }
        if (!confirmed) {
            select.value = activePreset;
            return;
        }
        if (action === "activate") {
            await presetRequest(`/presets/activate?name=${encodeURIComponent(target)}`, "POST");
        } else if (action === "create") {
            const result = await presetRequest("/presets", "POST", {name});
            committed = true;
            await presetRequest(`/presets/activate?name=${encodeURIComponent(result.name)}`, "POST");
        } else if (action === "rename") {
            await presetRequest(`/presets?name=${encodeURIComponent(activePreset)}`, "PUT", {name});
        } else if (action === "delete") {
            await presetRequest(`/presets?name=${encodeURIComponent(activePreset)}`, "DELETE");
        }
        committed = true;
        const refreshed = await refreshSettings();
        showTemporaryStatus(status, refreshed ? `활성 프리셋: ${activePreset}` : "프리셋 작업 완료 · 설정 동기화 실패");
    } catch (error) {
        const refreshed = await refreshSettings();
        const prefix = committed ? "프리셋 일부 작업 완료" : "프리셋 작업 확인 실패";
        showTemporaryStatus(status, `${prefix}: ${error.message}${refreshed ? "" : " · 설정 동기화 실패"}`, 7000);
    } finally {
        setSettingsBusy(false);
    }
}

// 03. 활성 프리셋 설정.
/** 서버 설정의 입력 요소 반영. */
async function loadConfig() {
    const statusElement = getInput("save-status");
    let loaded = false;
    settingsReady = false;

    try {
        const response = await fetch("/config");
        if (!response.ok) {
            throw new Error(`설정 조회 실패: HTTP ${response.status}`);
        }
        const config = await response.json();
        const fields = [
            [config?.generation, ["model", "sampler", "noise_schedule"], "string"],
            [config?.generation, ["width", "height", "steps", "prompt_guidance", "prompt_guidance_rescale"], "number"],
            [config?.prompt, ["base_prompt", "negative_prompt"], "string"],
            [config?.cache, ["max_cache_size", "webp_quality", "test_webp_quality"], "number"]
        ];
        const valid = fields.every(([group, keys, type]) =>
            keys.every(key => typeof group?.[key] === type
                && (type !== "number" || Number.isFinite(group[key])))
        );
        if (!valid) throw new Error("잘못된 설정 응답");

        // 기존 프리셋의 사용자 정의 선택값 보존.
        for (const id of ["model", "sampler", "noise_schedule"]) {
            const select = getInput(id);
            const value = config.generation[id];
            if (!Array.from(select.options).some(option => option.value === value)) {
                select.add(new Option(value, value));
            }
        }

        // 이미지 생성 옵션 반영.
        getInput("model").value = config.generation.model;
        getInput("width").value = config.generation.width;
        getInput("height").value = config.generation.height;
        getInput("steps").value = config.generation.steps;
        getInput("prompt_guidance").value = config.generation.prompt_guidance;
        getInput("sampler").value = config.generation.sampler;
        getInput("prompt_guidance_rescale").value = config.generation.prompt_guidance_rescale;
        getInput("noise_schedule").value = config.generation.noise_schedule;

        // 프롬프트 및 캐시 옵션 반영.
        getInput("base_prompt").value = config.prompt.base_prompt;
        getInput("negative_prompt").value = config.prompt.negative_prompt;
        resizeVisiblePrompt();
        getInput("max_cache_size").value = config.cache.max_cache_size / (1024 * 1024);
        getInput("webp_quality").value = config.cache.webp_quality;
        savedTestQuality = config.cache.test_webp_quality;
        for (const id of SETTING_IDS) getInput(id).removeAttribute("aria-invalid");
        savedFields = Object.fromEntries(SETTING_IDS.map(id => [id, getInput(id).value]));
        savedCacheLimit = config.cache.max_cache_size;
        savedDimension = lastEditedDimension;
        if (currentTab === "test" && !testInitialized) loadSavedTestSettings();
        updateCacheMeter();
        loaded = true;
        setStatus(statusElement, "");
    } catch (error) {
        setStatus(statusElement, "설정 정보를 불러오지 못했습니다.", "error");
        console.error("[Naify] 설정 조회 실패:", error);
    } finally {
        settingsReady = loaded && presetsReady;
        setSettingsBusy(settingsBusy);
    }

    return loaded;
}

/** 프리셋과 활성 설정의 순차 동기화 및 실패 시 저장 제한. */
async function refreshSettings() {
    let refreshed = false;
    presetsReady = false;
    settingsReady = false;
    setSettingsBusy(settingsBusy);

    try {
        await loadPresets();
        refreshed = await loadConfig();
        if (refreshed) getInput("preset-status").textContent = "";
    } catch (error) {
        console.error("[Naify] 프리셋 조회 실패:", error);
        getInput("preset-status").textContent = "프리셋 정보를 불러오지 못했습니다.";
    } finally {
        setSettingsBusy(settingsBusy);
    }

    return refreshed;
}

/** 현재 입력값을 NaifyConfig 요청 구조로 변환. */
function collectConfig() {
    const config = {
        generation: {
            model: getInput("model").value,
            width: Number(getInput("width").value),
            height: Number(getInput("height").value),
            steps: Number(getInput("steps").value),
            prompt_guidance: Number(getInput("prompt_guidance").value),
            sampler: getInput("sampler").value,
            prompt_guidance_rescale: Number(getInput("prompt_guidance_rescale").value),
            noise_schedule: getInput("noise_schedule").value
        },
        prompt: {
            base_prompt: getInput("base_prompt").value,
            negative_prompt: getInput("negative_prompt").value
        },
        cache: {
            max_cache_size: Math.round(Number(getInput("max_cache_size").value) * 1024 * 1024),
            webp_quality: Number(getInput("webp_quality").value),
            test_webp_quality: savedTestQuality
        }
    };

    return config;
}

/** 필수 수치 입력 및 서버 보정 대상 이외의 범위 검증. */
function validateSettings() {
    let invalid = null;
    for (const id of SETTING_IDS) {
        const input = getInput(id);
        if (input.type !== "number") continue;
        const value = input.valueAsNumber;
        const integer = ["width", "height", "steps", "webp_quality"].includes(id);
        const valid = input.value.trim() !== "" && Number.isFinite(value) &&
            (!integer || Number.isSafeInteger(value)) &&
            (id !== "max_cache_size" || (value > 0 && Number.isSafeInteger(Math.round(value * 1024 * 1024)))) &&
            (id !== "webp_quality" || (value >= 1 && value <= 100));
        input.setAttribute("aria-invalid", String(!valid));
        if (!valid && invalid === null) invalid = input;
    }

    return invalid;
}

/** 현재 설정 저장 및 서버 보정값 반영. */
async function saveConfig(statusElement = getInput("save-status")) {
    if (settingsBusy || !settingsReady || countChangedFields() === 0) return;
    normalizeResolutionFields("", lastEditedDimension, true);
    const invalid = validateSettings();
    if (invalid) {
        const tab = ["max_cache_size", "webp_quality"].includes(invalid.id) ? "cache" : "settings";
        selectTab(tab);
        if (tab === "settings") {
            collapsedSettings.delete("generation");
            syncSettingsCollapse();
        }
        invalid.focus();
        showTemporaryStatus(statusElement, "잘못된 숫자 입력값을 확인하세요.", 7000);
        return;
    }
    setSettingsBusy(true);

    try {
        const config = collectConfig();
        const response = await fetch("/config", {
            method: "PUT",
            headers: {
                "Content-Type": "application/json",
                "X-Naify-Resolution-Priority": lastEditedDimension
            },
            body: JSON.stringify(config)
        });

        if (!response.ok) {
            const message = await getResponseError(response);
            showTemporaryStatus(statusElement, `설정 저장 실패: ${message}`, 7000);
            return;
        }

        const refreshed = await loadConfig();
        showTemporaryStatus(statusElement, refreshed
            ? "설정 저장 완료!" : "설정 저장 완료 · 화면 갱신 실패");
        if (onboardingStep === "prompt") showOnboardingStep("integration");
        await loadCacheGallery();
    } catch (error) {
        // 응답 유실 시 저장 여부의 임의 판단 및 자동 재요청 방지.
        settingsReady = false;
        await refreshSettings();
        showTemporaryStatus(statusElement, "설정 저장 결과를 확인하지 못했습니다.", 7000);
        console.error("[Naify] 설정 저장 실패:", error);
    } finally {
        setSettingsBusy(false);
    }
}

// 04. API 키 관리.
/** API 키 등록 및 인증 상태 조회. */
async function loadApiKeyStatus() {
    const statusElement = getInput("api-key-status");

    try {
        const response = await fetch("/secrets/status");
        if (!response.ok) {
            throw new Error(`API 키 상태 조회 실패: HTTP ${response.status}`);
        }
        const data = await response.json();

        apiKeyValidation = data.validation;
        if (onboardingStep === "key") getInput("onboarding-keep-key").hidden = apiKeyValidation !== "valid";
        if (!data.configured) {
            setStatus(statusElement, "API 키가 등록되지 않았습니다.", "warning");
        } else if (data.validation === "valid") {
            setStatus(statusElement, "API 키 인증이 확인되었습니다.", "success");
        } else if (data.validation === "invalid") {
            setStatus(statusElement, "API 키가 유효하지 않습니다. 새 키를 등록하세요.", "error");
        } else {
            setStatus(statusElement, "API 키가 등록되어 있지만 인증을 확인하지 못했습니다.", "warning");
        }
        return data;
    } catch (error) {
        setStatus(statusElement, "API 키 등록 상태를 확인하지 못했습니다.", "error");
        console.error("[Naify] API 키 상태 조회 실패:", error);
    }
}

/** 신규 API 키 검증 및 변경. */
async function saveApiKey() {
    const button = getInput("save-api-key");
    if (button.disabled) return;
    const apiKeyInput = getInput("api-key");
    const statusElement = getInput("api-key-save-status");
    const apiKey = apiKeyInput.value.trim();

    // 빈 입력에 의한 기존 키 삭제 방지.
    if (apiKey.length === 0) {
        showTemporaryStatus(statusElement, "API 키를 입력하세요.");
        return;
    }

    // NaifySecrets 모델과 동일한 요청 필드.
    const data = { nai_api_key: apiKey };
    button.disabled = true;

    try {
        const response = await fetch("/secrets", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(data)
        });

        if (!response.ok) {
            const message = response.status === 401
                ? "잘못된 API 키입니다. 기존 키는 유지됩니다."
                : response.status === 503
                    ? "NovelAI 인증 서버에 연결할 수 없습니다. 기존 키는 유지됩니다."
                    : `API 키 변경 실패 (HTTP ${response.status})`;
            showTemporaryStatus(statusElement, message);
            return;
        }

        showTemporaryStatus(statusElement, "API 키가 변경되었습니다!");
        apiKeyInput.value = ""; // 입력란의 인증 정보 노출 방지.
        if (onboardingStep === "key") showOnboardingStep("prompt");
        await loadApiKeyStatus();
    } catch (error) {
        showTemporaryStatus(statusElement, "Naify가 응답하지 않습니다.");
        // API 키 원문의 콘솔 기록 금지.
        console.error("[Naify] API 키 변경 실패:", error);
    } finally {
        button.disabled = false;
    }
}

// 05. 캐시 갤러리.
let cacheGalleryVersion = 0;
let cacheImages = [];
let cacheImageIndex = new Map();

/** 정렬용 배열 및 ID별 이미지 인덱스의 동기화. */
function setCacheImages(images) {
    cacheImages = images;
    cacheImageIndex = new Map(images.map(image => [image.id, image]));
}
let cacheSize = null;
let galleryRenderKey = null;
let galleryPendingKey = null;
let cacheRenderVersion = 0;
let cacheSummaryVersion = 0;
let cacheImagesLoaded = false;
const CACHE_RENDER_BATCH = 24;
const CACHE_PAGE_SIZE = 48;
let galleryImages = [];
let galleryRenderedCount = 0;
let galleryTargetCount = 0;
let galleryAppending = false;
let reusableCacheItems = new Map();
let galleryObserver = null;
const MIN_CACHE_CELL_WIDTH = 72;
const COMPACT_CACHE_CELL_WIDTH = 64;
const DEFAULT_CACHE_CELL_WIDTH = 180;
const MOBILE_CACHE_COLUMNS = 4;
let preferredCacheColumns = null;
let cacheColumnObserver = null;

/** 가용 너비 및 간격 기반 열 개수 제한과 기본값 산정. */
function calculateCacheColumns(width, gap, mobile, preferred) {
    let maximum = Math.max(1, Math.floor((width + gap) / (MIN_CACHE_CELL_WIDTH + gap)));
    // 좁은 휴대폰에서도 조작 가능한 범위 내 4열 선택 유지.
    if (mobile && width >= MOBILE_CACHE_COLUMNS * COMPACT_CACHE_CELL_WIDTH + (MOBILE_CACHE_COLUMNS - 1) * gap) {
        maximum = Math.max(maximum, MOBILE_CACHE_COLUMNS);
    }
    const defaultColumns = mobile ? MOBILE_CACHE_COLUMNS
        : Math.max(1, Math.floor((width + gap) / (DEFAULT_CACHE_CELL_WIDTH + gap)));
    const columns = Math.max(1, Math.min(maximum, preferred ?? defaultColumns));
    const layout = { maximum, columns };

    return layout;
}

/** 선택한 열 개수와 현재 갤러리의 가용 공간 동기화. */
function updateCacheColumns() {
    const gallery = getInput("cache-gallery");
    const width = gallery.clientWidth;
    if (width <= 0 || currentTab !== "cache") return;

    const gap = Number.parseFloat(getComputedStyle(gallery).columnGap) || 0;
    const mobile = window.matchMedia("(max-width: 768px)").matches;
    const layout = calculateCacheColumns(width, gap, mobile, preferredCacheColumns);
    const slider = getInput("thumbnail-columns");
    slider.max = String(layout.maximum);
    slider.value = String(layout.columns);
    slider.disabled = layout.maximum <= 1;
    slider.setAttribute("aria-valuetext", layout.columns + "열");
    getInput("thumbnail-columns-value").textContent = layout.columns + "열";
    if (gallery.style.getPropertyValue("--cache-columns") !== String(layout.columns)) {
        gallery.style.setProperty("--cache-columns", String(layout.columns));
    }
}

/** 슬라이더 입력과 갤러리 크기 변화 감시. */
function initializeCacheColumns() {
    getInput("thumbnail-columns").addEventListener("input", () => {
        preferredCacheColumns = Number(getInput("thumbnail-columns").value);
        updateCacheColumns();
    });

    cacheColumnObserver = new ResizeObserver(updateCacheColumns);
    cacheColumnObserver.observe(getInput("cache-gallery-panel"));
    window.addEventListener("resize", updateCacheColumns);
}
const regeneratedImageVersions = new Map();
const unavailableRegeneration = new Map();

/** 탭 표시와 브라우저 페인트 이후 후속 작업 실행. */
async function afterCachePaint() {
    await new Promise(resolve => {
        if (document.hidden) {
            setTimeout(resolve, 0);
        } else {
            requestAnimationFrame(() => requestAnimationFrame(resolve));
        }
    });
}

/** 전체 목록을 조회하지 않는 상단 캐시 용량 갱신. */
async function loadCacheSummary() {
    const version = ++cacheSummaryVersion;
    let refreshed = false;
    try {
        const response = await fetch("/cache/summary", { cache: "no-store" });
        if (!response.ok) throw new Error(await getResponseError(response));
        const data = await response.json();
        if (version !== cacheSummaryVersion) {
            const superseded = null;
            return superseded;
        }
        if (!Number.isFinite(data?.cache_size) || data.cache_size < 0) throw new Error("잘못된 캐시 용량 응답");
        cacheSize = data.cache_size;
        updateCacheMeter();
        refreshed = true;
    } catch (error) {
        if (version === cacheSummaryVersion) {
            cacheSize = null;
            updateCacheMeter();
            console.error("[Naify] 캐시 용량 조회 실패:", error);
        }
    }

    return refreshed;
}

/** 저장된 캐시 용량 정책 기준 사용량 표시. */
function updateCacheMeter() {
    const meter = getInput("cache-meter");
    const label = getInput("cache-meter-label");
    const usage = cacheSize === null ? null : cacheSize / (1024 * 1024);
    const limit = savedCacheLimit === null ? null : savedCacheLimit / (1024 * 1024);
    const ratio = usage === null || limit === null || limit <= 0 ? 0 : usage / limit * 100;
    getInput("overview-cache").textContent = usage === null ? "—" : usage.toFixed(1) + " MB";
    getInput("overview-cache-limit").textContent = limit === null ? "/ — MB" : "/ " + Number(limit.toFixed(2)) + " MB";
    const overviewMeter = getInput("overview-cache-meter");
    for (const [bar, fill] of [[meter, "cache-meter-fill"], [overviewMeter, "overview-cache-fill"]]) {
        getInput(fill).style.width = Math.min(100, ratio) + "%";
        if (usage === null || limit === null) bar.removeAttribute("aria-valuenow");
        else bar.setAttribute("aria-valuenow", String(Math.min(100, Math.round(ratio))));
        bar.classList.toggle("over-limit", ratio > 100);
    }
    label.textContent = usage === null || limit === null ? "저장된 용량 확인 중..."
        : `${usage.toFixed(2)} / ${limit.toFixed(2)} MB · ${ratio.toFixed(1)}%`;
}

/** 선택한 기준의 캐시 이미지 정렬. */
function sortedCacheImages() {
    const sort = getInput("cache-sort").value;
    const images = [...cacheImages].sort((a, b) => {
        if (sort === "oldest") return a.modified_at - b.modified_at;
        if (sort === "size") return b.size - a.size || b.modified_at - a.modified_at;
        return b.modified_at - a.modified_at;
    });

    return images;
}

/** 갤러리 표시 상태 및 파일 변경 기반 썸네일 렌더링. */
function renderVisibleCache() {
    if (currentTab !== "cache" || !cacheImagesLoaded) return;
    const images = sortedCacheImages();
    const key = JSON.stringify(images.map(image => [image.id, image.modified_at, image.size, regeneratedImageVersions.get(image.id) ?? 0]));
    if (key !== galleryRenderKey && key !== galleryPendingKey) {
        renderCacheGallery(images, key);
    } else if (key === galleryRenderKey && galleryPendingKey === null) {
        finishedLiveCards.clear();
        syncGalleryRegeneration();
    }
}

/** 썸네일과 상세창의 공통 조작 상태 갱신. */
function syncCacheItem(item) {
    const id = item.dataset.imageId;
    const busy = !queueConnected || updateRestarting || regeneratingImages.has(id) || deletingImages.has(id) || clearingCache || queueState.active?.id === id;
    item.hidden = liveCard?.dataset.liveId === id;
    const unavailable = unavailableRegeneration.get(id) === item.dataset.imageUrl;
    item.classList.toggle("regenerating", regeneratingImages.has(id));
    const image = cacheImageIndex.get(id);
    const favoriteButton = item.querySelector(".cache-favorite-button");
    if (image && favoriteButton) syncFavoriteButton(favoriteButton, image);
    for (const button of item.querySelectorAll("[data-cache-action]")) {
        button.disabled = busy || (button.dataset.cacheAction === "delete" ? image?.favorite === true || favoriteRequests.has("cache:" + id) : unavailable);
    }
}

/** 렌더링된 개별 이미지의 조작 상태 갱신. */
function syncGalleryRegeneration() {
    for (const item of getInput("cache-gallery").querySelectorAll("figure[data-image-id]")) {
        syncCacheItem(item);
    }
    getInput("clear-cache").disabled = !queueConnected || updateRestarting || clearingCache || regeneratingImages.size > 0 || deletingImages.size > 0;
}

/** 선택 이미지와 정렬된 갤러리 순서의 탐색 상태 동기화. */
function syncImageNavigation() {
    const images = sortedCacheImages();
    const index = images.findIndex(image => image.id === selectedCacheImage?.id);
    getInput("image-prev").disabled = index <= 0;
    getInput("image-next").disabled = index < 0 || index >= images.length - 1;
    getInput("image-position").textContent = index < 0 ? "—" : `${index + 1} / ${images.length}`;
}

/** 현재 정렬 순서의 인접 캐시 이미지 선택. */
function navigateImage(offset) {
    const images = sortedCacheImages();
    const index = images.findIndex(image => image.id === selectedCacheImage?.id);
    const target = images[index + offset];
    if (index >= 0 && target) showImageDialog(target);
}


/** 파일 수정 시각을 이용한 동일 이미지 ID의 브라우저 캐시 우회. */
function getCacheImageUrl(image) {
    const revision = regeneratedImageVersions.get(image.id) ?? 0;
    const imageUrl = `/cache/image/${encodeURIComponent(image.id)}?v=${encodeURIComponent(image.modified_at)}-${revision}`;

    return imageUrl;
}

// 동일한 벡터 아이콘의 썸네일 및 상세창 재사용.
const CACHE_ACTION_LABELS = {
    original: "원본 설정으로 재생성",
    current: "현재 저장된 설정으로 재생성",
    delete: "이미지 삭제"
};

/** 순환 화살표, 중앙 느낌표 및 휴지통 SVG 생성. */
function createCacheActionIcon(action) {
    const namespace = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(namespace, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "24");
    svg.setAttribute("height", "24");
    svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.9");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const paths = action === "delete"
        ? ["M3 6h18", "M9 6V4h6v2", "M5 6l1 15h12l1-15", "M10 10v7", "M14 10v7"]
        : action === "favorite" ? ["M12 2.5l2.93 5.94 6.56.95-4.75 4.63 1.12 6.53L12 17.47l-5.86 3.08 1.12-6.53-4.75-4.63 6.56-.95Z"]
        : action === "close" ? ["M6 6l12 12", "M18 6 6 18"]
        : action === "chevron" ? ["m6 9 6 6 6-6"]
        : action === "create" ? ["M12 5v14", "M5 12h14"]
        : action === "rename" ? ["M4 20l4-1L20 7l-4-4L4 15Z", "M13 6l4 4"]
        : ["M20 4v7h-7", "M20 11a8 8 0 1 0-2.9 7.2"];
    if (action === "current") paths.push("M12 8v4", "M12 15h0.01");
    for (const value of paths) {
        const path = document.createElementNS(namespace, "path");
        path.setAttribute("d", value);
        svg.appendChild(path);
    }

    return svg;
}

/** 썸네일용 접근 가능한 아이콘 버튼 생성. */
function createCacheActionButton(image, action) {
    const button = document.createElement("button");
    const label = CACHE_ACTION_LABELS[action];
    button.type = "button";
    button.className = "cache-action-button";
    button.dataset.cacheAction = action;
    button.title = label;
    button.setAttribute("aria-label", label + " · " + image.id.slice(0, 6));
    button.appendChild(createCacheActionIcon(action));
    button.addEventListener("click", () => {
        if (action === "delete") deleteCachedImage(image);
        else regenerateImage(image, action);
    });

    return button;
}

// 이미지별 즐겨찾기 변경 중 중복 요청 방지.
const favoriteRequests = new Set();

/** 즐겨찾기 버튼의 표시 및 접근성 상태 동기화. */
function syncFavoriteButton(button, image, test = false) {
    const favorite = image?.favorite === true;
    const icon = button.querySelector("svg");
    icon.setAttribute("fill", favorite ? "currentColor" : "none");
    button.classList.toggle("is-favorite", favorite);
    button.setAttribute("aria-pressed", String(favorite));
    button.title = favorite ? "즐겨찾기 해제" : "즐겨찾기 추가";
    button.setAttribute("aria-label", button.title);
    const key = (test ? "test:" : "cache:") + image?.id;
    button.disabled = !image || !queueConnected || updateRestarting || favoriteRequests.has(key) ||
        (test ? testCacheBusy : clearingCache || deletingImages.has(image.id));
}

/** 일반 및 테스트 캐시의 공통 즐겨찾기 변경. */
async function toggleCacheFavorite(image, test = false) {
    const key = (test ? "test:" : "cache:") + image.id;
    if (favoriteRequests.has(key) || !queueConnected || updateRestarting) return;
    favoriteRequests.add(key);
    if (test) syncTestControls();
    else syncRegenerationButtons();
    const dialog = getInput(test ? "test-image-dialog" : "image-dialog");
    const status = getInput(dialog.open ? (test ? "test-image-status" : "image-dialog-status") :
        (test ? "test-cache-action-status" : "cache-action-status"));
    try {
        const prefix = test ? "/test-cache" : "/cache";
        const response = await fetch(prefix + "/image/" + encodeURIComponent(image.id) + "/favorite", {
            method: "PUT", headers: {"Content-Type": "application/json", "X-Naify-Action": "set-favorite"},
            body: JSON.stringify({favorite: !image.favorite})
        });
        if (!response.ok) throw new Error(await getResponseError(response));
        const result = await response.json();
        image.favorite = result.favorite;
        const index = test ? testCacheImageIndex : cacheImageIndex;
        const current = index.get(image.id);
        if (current) current.favorite = result.favorite;
        if (test) {
            if (testSelectedImage?.id === image.id) testSelectedImage.favorite = result.favorite;
            await loadTestCache();
        } else {
            if (selectedCacheImage?.id === image.id) selectedCacheImage.favorite = result.favorite;
            await loadCacheGallery();
        }
    } catch (error) {
        showTemporaryStatus(status, "즐겨찾기 변경 실패: " + error.message);
    } finally {
        favoriteRequests.delete(key);
        if (test) syncTestControls();
        else syncRegenerationButtons();
    }
}

/** 썸네일에 독립된 즐겨찾기 버튼 구성. */
function createFavoriteButton(image, test = false) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "cache-favorite-button";
    button.appendChild(createCacheActionIcon("favorite"));
    syncFavoriteButton(button, image, test);
    button.addEventListener("click", () => {
        const index = test ? testCacheImageIndex : cacheImageIndex;
        const current = index.get(image.id);
        if (current) toggleCacheFavorite(current, test);
    });

    return button;
}

/** 이미지와 독립된 세 개의 캐시 조작 버튼 구성. */
function createCacheImageElement(image) {
    const completed = finishedLiveCards.get(image.id);
    const item = completed ?? document.createElement("figure");
    if (completed) {
        finishedLiveCards.delete(image.id);
        item.replaceChildren();
        delete item.dataset.liveId;
        item.className = "cache-generation-finished";
    }
    item.dataset.imageId = image.id;
    item.dataset.imageUrl = getCacheImageUrl(image);
    const thumbnail = document.createElement("div");
    thumbnail.className = "cache-thumbnail";
    const preview = document.createElement("img");
    const openImage = document.createElement("button");
    openImage.type = "button";
    openImage.className = "cache-image-link";
    openImage.title = "이미지 상세 보기";
    openImage.setAttribute("aria-label", `이미지 ${image.id.slice(0, 8)} 상세 보기`);
    openImage.addEventListener("click", () => showImageDialog(image));
    preview.src = item.dataset.imageUrl;
    preview.alt = `이미지 ${image.id.slice(0, 8)}`;
    preview.loading = "lazy";
    preview.decoding = "async";
    openImage.appendChild(preview);

    const regenerationLabel = document.createElement("span");
    regenerationLabel.className = "regeneration-label";
    regenerationLabel.textContent = "재생성 중";
    thumbnail.append(openImage, regenerationLabel, createFavoriteButton(image));
    const actions = document.createElement("div");
    actions.className = "cache-thumbnail-actions";
    for (const action of ["original", "current", "delete"]) {
        actions.appendChild(createCacheActionButton(image, action));
    }
    item.append(thumbnail, actions);
    syncCacheItem(item);

    return item;
}

// 단일 활성 생성 카드와 최신 프리뷰 객체 URL.
let liveCard = null;
const finishedLiveCards = new Map();
let liveToken = null;
let livePreviewRevision = 0;
let livePreviewUrl = null;
let livePreviewRequest = 0;

/** 이전 작업 프리뷰의 요청 무효화 및 메모리 정리. */
function clearLiveGeneration() {
    livePreviewRequest += 1;
    if (livePreviewUrl !== null) URL.revokeObjectURL(livePreviewUrl);
    livePreviewUrl = null;
    livePreviewRevision = 0;
    liveToken = null;
    if (liveCard) liveCard.remove();
    liveCard = null;
    const empty = getInput("cache-gallery").querySelector(":scope > p");
    if (empty) empty.hidden = false;
}

/** 활성 작업에만 할당되는 고정 크기 썸네일 구성. */
function createLiveGenerationCard(active) {
    const item = document.createElement("figure");
    item.className = "live-generation-card";
    item.dataset.liveId = active.id;
    const preview = document.createElement("div");
    preview.className = "live-generation-preview";
    const image = document.createElement("img");
    image.alt = "생성 중인 이미지 미리보기";
    image.hidden = true;
    const spinner = document.createElement("div");
    spinner.className = "live-generation-spinner";
    spinner.appendChild(createCacheActionIcon("original"));
    const status = document.createElement("span");
    status.className = "live-generation-status";
    status.setAttribute("role", "status");
    preview.append(image, spinner, status);
    const progress = document.createElement("div");
    progress.className = "live-generation-progress";
    progress.appendChild(document.createElement("div"));
    const actions = document.createElement("div");
    actions.className = "cache-thumbnail-actions";
    for (const action of ["original", "current", "delete"]) {
        const button = createCacheActionButton(active, action);
        button.disabled = true;
        actions.appendChild(button);
    }
    preview.appendChild(progress);
    item.append(preview, actions);

    return item;
}

/** 최신 프리뷰만 로드하고 이전 작업의 지연 응답 무시. */
async function loadLivePreview(revision, token) {
    const requestId = ++livePreviewRequest;
    let url = null;
    try {
        const response = await fetch("/generation/preview/" + revision, {
            cache:"no-store", headers:{"X-Naify-Action":"read-preview"}
        });
        if (!response.ok) {
            if (requestId === livePreviewRequest && token === liveToken) livePreviewRevision = 0;
            return;
        }
        const blob = await response.blob();
        if (requestId !== livePreviewRequest || token !== liveToken || !liveCard) return;
        url = URL.createObjectURL(blob);
        const loader = new Image();
        loader.src = url;
        await loader.decode();
        if (requestId !== livePreviewRequest || token !== liveToken || !liveCard) return;
        const image = liveCard.querySelector("img");
        image.src = url;
        image.hidden = false;
        liveCard.querySelector(".live-generation-spinner").hidden = true;
        if (livePreviewUrl !== null) URL.revokeObjectURL(livePreviewUrl);
        livePreviewUrl = url;
        url = null;
    } catch (error) {
        // 중간 프레임 오류의 최종 이미지 생성과 분리.
        if (requestId === livePreviewRequest && token === liveToken) livePreviewRevision = 0;
        console.debug("[Naify] 프리뷰 조회 실패");
    } finally {
        if (url !== null) URL.revokeObjectURL(url);
    }
}

/** 대기 요청 제외 및 활성 작업 한 장의 상태 갱신. */
function syncLiveGeneration() {
    const active = queueConnected ? queueState.active : null;
    if (currentTab !== "cache" || !active) return;
    if (active.test_token) {
        if (liveCard) preserveFinishedLiveCard();
        return;
    }
    const token = active.id + ":" + active.started_at;
    if (token !== liveToken) {
        preserveFinishedLiveCard();
        liveToken = token;
        liveCard = createLiveGenerationCard(active);
        getInput("cache-gallery").prepend(liveCard);
        const empty = getInput("cache-gallery").querySelector(":scope > p");
        if (empty) empty.hidden = true;
        syncRegenerationButtons();
    }
    const status = liveCard.querySelector(".live-generation-status");
    const stage = active.stage || (active.progress > 0 ? "streaming" : "requesting");
    status.textContent = stage === "saving" ? "저장 중..." : stage === "requesting"
        ? "API 응답 대기" : active.progress + "%";
    liveCard.querySelector(".live-generation-progress > div").style.width = active.progress + "%";
    if (Number.isInteger(active.preview_revision) && active.preview_revision > 0
        && active.preview_revision !== livePreviewRevision) {
        livePreviewRevision = active.preview_revision;
        loadLivePreview(active.preview_revision, token);
    }
}

/** 작업 전환 시 이전 카드 보존 및 프리뷰 자원 해제. */
function preserveFinishedLiveCard() {
    if (liveCard) {
        finishedLiveCards.set(liveCard.dataset.liveId, liveCard);
        if (finishedLiveCards.size > 48) finishedLiveCards.delete(finishedLiveCards.keys().next().value);
    }
    clearLiveGeneration();
}

/** 완료된 작업의 카드와 서버 캐시 목록 동기화. */
function settleLiveGeneration(images) {
    if (!queueState.active && liveCard) preserveFinishedLiveCard();
    const ids = new Set(images.map(image => image.id));
    for (const id of finishedLiveCards.keys()) {
        if (!ids.has(id)) finishedLiveCards.delete(id);
    }
    syncRegenerationButtons();
}

/** 탭 이탈 시 대량 썸네일 DOM 정리 및 목록 데이터 유지. */
function resetCacheGallery(preserveLive = false) {
    cacheRenderVersion += 1;
    galleryRenderKey = null;
    galleryPendingKey = null;
    galleryImages = [];
    galleryRenderedCount = 0;
    galleryTargetCount = 0;
    galleryAppending = false;
    reusableCacheItems.clear();
    if (!preserveLive) {
        clearLiveGeneration();
        finishedLiveCards.clear();
    }
    const gallery = getInput("cache-gallery");
    if (preserveLive && liveCard) gallery.replaceChildren(liveCard);
    else gallery.replaceChildren();
    getInput("cache-load-more").hidden = true;
}

/** 현재 표시 수 및 남은 이미지 수 안내. */
function syncGalleryMore() {
    const button = getInput("cache-load-more");
    const remaining = galleryImages.length - galleryRenderedCount;
    button.hidden = currentTab !== "cache" || remaining <= 0;
    button.disabled = galleryAppending;
    button.textContent = "더 보기 · " + galleryRenderedCount + " / " + galleryImages.length;
}

/** 한 묶음의 썸네일만 프레임별 추가 및 중복 로딩 방지. */
async function appendCacheGallery() {
    if (galleryAppending || currentTab !== "cache" || galleryRenderedCount >= galleryImages.length) return;
    const version = cacheRenderVersion;
    const gallery = getInput("cache-gallery");
    galleryAppending = true;
    galleryTargetCount = Math.min(galleryImages.length, Math.max(galleryTargetCount, galleryRenderedCount + CACHE_PAGE_SIZE));
    syncGalleryMore();
    try {
        while (galleryRenderedCount < galleryTargetCount) {
            if (version !== cacheRenderVersion || currentTab !== "cache") return;
            const end = Math.min(galleryTargetCount, galleryRenderedCount + CACHE_RENDER_BATCH);
            let index = galleryRenderedCount;
            for (const image of galleryImages.slice(galleryRenderedCount, end)) {
                const reusable = reusableCacheItems.get(image.id);
                const useExisting = reusable && reusable.dataset.imageUrl === getCacheImageUrl(image) && !finishedLiveCards.has(image.id);
                const item = useExisting ? reusable : createCacheImageElement(image);
                if (!useExisting && reusable) reusable.remove();
                reusableCacheItems.delete(image.id);
                syncCacheItem(item);
                const position = gallery.children[index + (liveCard ? 1 : 0)] ?? null;
                if (position !== item) gallery.insertBefore(item, position);
                index += 1;
            }
            galleryRenderedCount = end;
            if (galleryRenderedCount < galleryTargetCount) await afterCachePaint();
        }
    } finally {
        if (version === cacheRenderVersion) {
            galleryAppending = false;
            if (galleryPendingKey !== null) galleryRenderKey = galleryPendingKey;
            galleryPendingKey = null;
            syncGalleryMore();
            syncGalleryRegeneration();
            finishedLiveCards.clear();
            for (const item of reusableCacheItems.values()) item.remove();
            reusableCacheItems.clear();
            // 화면 안에 계속 남아 있는 더 보기 버튼의 다음 묶음 감지.
            if (galleryObserver && !getInput("cache-load-more").hidden) {
                galleryObserver.unobserve(getInput("cache-load-more"));
                galleryObserver.observe(getInput("cache-load-more"));
            }
        }
    }
}

/** 목록 변경 시 현재 렌더링 범위만 재구성. */
function renderCacheGallery(images, key) {
    const gallery = getInput("cache-gallery");
    const previousCount = galleryRenderedCount;
    const existing = new Map(Array.from(gallery.querySelectorAll("figure[data-image-id]"), item => [item.dataset.imageId, item]));
    // 기존 노드의 유지 및 이전 분할 렌더링 무효화.
    cacheRenderVersion += 1;
    galleryRenderKey = null;
    galleryAppending = false;
    galleryRenderedCount = 0;
    reusableCacheItems = existing;
    gallery.querySelector(":scope > p")?.remove();
    galleryPendingKey = key;
    galleryImages = images;
    galleryTargetCount = Math.min(images.length, Math.max(CACHE_PAGE_SIZE, previousCount));
    if (images.length === 0) {
        finishedLiveCards.clear();
        for (const item of reusableCacheItems.values()) item.remove();
        reusableCacheItems.clear();
        const empty = document.createElement("p");
        empty.textContent = "생성된 이미지가 없습니다.";
        empty.hidden = liveCard !== null;
        gallery.appendChild(empty);
        galleryRenderKey = key;
        galleryPendingKey = null;
        syncGalleryMore();
        return;
    }
    appendCacheGallery();
}

/** 스크롤 접근 시 다음 썸네일 묶음 자동 표시 및 수동 더 보기 지원. */
function initializeGalleryPagination() {
    const button = getInput("cache-load-more");
    button.addEventListener("click", appendCacheGallery);
    galleryObserver = new IntersectionObserver(entries => {
        if (entries.some(entry => entry.isIntersecting)) appendCacheGallery();
    }, { rootMargin: "240px 0px" });
    galleryObserver.observe(button);
}

/** 캐시 목록 조회 및 최신 요청의 응답만 반영. */
async function loadCacheGallery() {
    if (currentTab !== "cache") {
        await loadCacheSummary();
        const deferred = null;
        return deferred;
    }

    const version = ++cacheGalleryVersion;
    const statusElement = getInput("cache-status");
    let refreshed = false;
    if (!cacheImagesLoaded) setStatus(statusElement, "이미지 목록을 불러오는 중...");
    await afterCachePaint();
    if (version !== cacheGalleryVersion || currentTab !== "cache") {
        const superseded = null;
        return superseded;
    }
    cacheSummaryVersion += 1;
    // 이전 목록은 화면 표시 이후 필요한 묶음만 복원.
    if (cacheImagesLoaded && galleryRenderKey === null && galleryPendingKey === null) {
        renderVisibleCache();
    }

    try {
        const response = await fetch("/cache/status", { cache: "no-store" });
        if (!response.ok) {
            throw new Error(`캐시 조회 실패: HTTP ${response.status}`);
        }

        const data = await response.json();
        if (version !== cacheGalleryVersion) {
            const superseded = null;
            return superseded;
        }
        const valid = Number.isFinite(data?.cache_size) && data.cache_size >= 0
            && Number.isInteger(data.image_count) && data.image_count >= 0
            && Array.isArray(data.images) && data.images.every(image =>
                typeof image?.id === "string" && typeof image.path === "string"
                && Number.isFinite(image.size) && Number.isFinite(image.modified_at));
        if (!valid) throw new Error("잘못된 캐시 응답");

        setStatus(statusElement, `저장된 이미지 ${data.image_count}개`);
        setCacheImages(data.images);
        settleLiveGeneration(cacheImages);
        cacheImagesLoaded = true;
        cacheSize = data.cache_size;
        for (const id of unavailableRegeneration.keys()) {
            const image = cacheImageIndex.get(id);
            if (!image || getCacheImageUrl(image) !== unavailableRegeneration.get(id)) unavailableRegeneration.delete(id);
        }
        updateCacheMeter();
        renderVisibleCache();
        syncImageNavigation();

        // 상세 화면의 선택 이미지와 갱신된 캐시 파일 정보 동기화.
        if (selectedCacheImage) {
            const updatedImage = cacheImageIndex.get(selectedCacheImage.id);
            if (updatedImage && updatedImage.modified_at !== selectedCacheImage.modified_at) {
                if (regeneratingImages.has(updatedImage.id)) {
                    // 재생성 요청 완료 경로의 상세 메타데이터 갱신과 중복 방지.
                    selectedCacheImage = updatedImage;
                } else {
                    showImageDialog(updatedImage);
                }
            } else if (!updatedImage) {
                imageDialogVersion += 1;
                selectedImageRegenerable = false;
                getInput("copy-metadata").disabled = true;
                getInput("image-metadata").textContent = "이미지가 삭제되었거나 존재하지 않습니다.";
                syncRegenerationButtons();
                setStatus(getInput("image-dialog-status"), "캐시에 이미지가 없습니다.", "warning");
            }
        }
        refreshed = true;
    } catch (error) {
        if (version !== cacheGalleryVersion) {
            const superseded = null;
            return superseded;
        }
        setStatus(statusElement, "이미지 목록을 불러오지 못했습니다.", "error");
        if (!queueState.active) {
            clearLiveGeneration();
            syncGalleryRegeneration();
        }
        renderVisibleCache();
        cacheSize = null;
        updateCacheMeter();
        console.error("[Naify] 캐시 조회 실패:", error);
    }

    return refreshed;
}

// 06. 이미지 상세 및 재생성.
let selectedCacheImage = null;
let imageDialogVersion = 0;
let selectedImageRegenerable = false;
const regeneratingImages = new Set();
const deletingImages = new Set();
let clearingCache = false;

/** 재생성 버튼의 활성 상태 변경. */
function setRegenerationButtonsDisabled(disabled) {
    getInput("image-regenerate-original").disabled = disabled;
    getInput("image-regenerate-current").disabled = disabled;
}

/** 선택 이미지의 재생성 가능 여부 및 개별 요청 상태에 따른 버튼 활성화. */
function syncRegenerationButtons() {
    const id = selectedCacheImage?.id;
    const exists = id !== undefined && cacheImageIndex.has(id);
    const busy = !queueConnected || updateRestarting || clearingCache || regeneratingImages.has(id) || deletingImages.has(id) || queueState.active?.id === id;
    const image = cacheImageIndex.get(id);
    syncFavoriteButton(getInput("image-dialog-favorite"), image);
    const disabled = !exists || busy || !selectedImageRegenerable;
    setRegenerationButtonsDisabled(disabled);
    getInput("image-delete").disabled = !exists || busy || cacheImageIndex.get(id)?.favorite === true || favoriteRequests.has("cache:" + id);
    syncGalleryRegeneration();
}

/** 선택 이미지 상세 표시 및 재생성 정보 조회. */
async function showImageDialog(image) {
    const version = ++imageDialogVersion;
    selectedCacheImage = image;
    selectedImageRegenerable = false;
    const imageId = image.id;
    getInput("image-dialog-preview").src = getCacheImageUrl(image);
    getInput("image-dialog-path").value = image.path;
    const date = new Date(image.modified_at * 1000);
    getInput("image-date").textContent = date.toLocaleDateString("ko-KR");
    getInput("image-time").textContent = date.toLocaleTimeString("ko-KR");
    getInput("image-size").textContent = (image.size / 1024).toFixed(1) + " KB";
    clearTimeout(statusTimers.get(getInput("image-dialog-status")));
    setStatus(getInput("image-dialog-status"), "재생성 정보 확인 중...");
    syncRegenerationButtons();
    syncImageNavigation();
    getInput("image-metadata").textContent = "조회 중...";
    getInput("copy-metadata").disabled = true;
    const dialog = getInput("image-dialog");
    if (!dialog.open) dialog.showModal();
    try {
        const response = await fetch(`/cache/image/${encodeURIComponent(imageId)}/metadata`, {
            cache: "no-store", headers: { "X-Naify-Action": "read-metadata" }
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        if (version !== imageDialogVersion || selectedCacheImage?.id !== imageId) return;
        selectedImageRegenerable = data.available === true && data.metadata !== null
            && typeof data.metadata === "object";
        if (selectedImageRegenerable) unavailableRegeneration.delete(imageId);
        else if (data.available === false) unavailableRegeneration.set(imageId, getCacheImageUrl(image));
        getInput("image-metadata").textContent = selectedImageRegenerable
            ? JSON.stringify(data.metadata, null, 2) : "생성 당시 정보가 없습니다.";
        getInput("copy-metadata").disabled = !selectedImageRegenerable;
        syncRegenerationButtons();
        setStatus(getInput("image-dialog-status"), regeneratingImages.has(imageId)
            ? "재생성 대기 또는 진행 중..."
            : data.available ? "" : "이 이미지에는 Naify 재생성 정보가 없습니다.", data.available ? "neutral" : "warning");
    } catch (error) {
        if (version === imageDialogVersion && selectedCacheImage?.id === imageId) {
            setStatus(getInput("image-dialog-status"), "재생성 정보를 읽지 못했습니다.", "error");
            getInput("image-metadata").textContent = "메타데이터 조회 실패";
        }
    }
}

/** 갤러리 및 상세창의 공통 이미지 재생성 요청. */
async function regenerateImage(image, mode) {
    const imageId = image.id;
    if (!queueConnected || updateRestarting || clearingCache || regeneratingImages.has(imageId) || deletingImages.has(imageId)
        || queueState.active?.id === imageId || unavailableRegeneration.get(imageId) === getCacheImageUrl(image)) return;

    const status = getInput("image-dialog-status");
    const galleryStatus = getInput("cache-action-status");
    regeneratingImages.add(imageId);
    syncRegenerationButtons();
    const pending = imageId.slice(0, 6) + " · 재생성 대기 또는 진행 중...";
    setStatus(galleryStatus, pending);
    if (selectedCacheImage?.id === imageId) setStatus(status, "재생성 대기 또는 진행 중...");
    let receivedResponse = false;
    try {
        const response = await fetch(`/cache/image/${encodeURIComponent(imageId)}/regenerate/${mode}`, {
            method: "POST",
            headers: { "X-Naify-Action": "regenerate-image" }
        });
        receivedResponse = true;
        if (!response.ok) {
            const message = await getResponseError(response);
            if (response.status === 409 && message.includes("no Naify regeneration metadata")) {
                unavailableRegeneration.set(imageId, getCacheImageUrl(image));
            }
            throw new Error(message);
        }
        const revision = regeneratedImageVersions.get(imageId) ?? 0;
        regeneratedImageVersions.set(imageId, revision + 1);
        unavailableRegeneration.delete(imageId);
        const refreshed = await loadCacheGallery();
        const message = refreshed === false ? "재생성 완료 · 목록 갱신 실패" : "재생성 완료!";
        showTemporaryStatus(galleryStatus, imageId.slice(0, 6) + " · " + message);
        if (selectedCacheImage?.id === imageId) {
            const updatedImage = cacheImageIndex.get(imageId);
            if (updatedImage && refreshed !== false) {
                await showImageDialog(updatedImage);
            } else {
                getInput("image-dialog-preview").src = getCacheImageUrl(selectedCacheImage);
            }
            if (selectedCacheImage?.id === imageId) showTemporaryStatus(status, message);
        }
    } catch (error) {
        await loadCacheGallery();
        const prefix = receivedResponse ? "재생성 실패" : "재생성 결과 확인 실패";
        showTemporaryStatus(galleryStatus, imageId.slice(0, 6) + " · " + prefix + ": " + error.message, 7000);
        if (selectedCacheImage?.id === imageId) {
            showTemporaryStatus(status, prefix + ": " + error.message, 7000);
        }
    } finally {
        regeneratingImages.delete(imageId);
        syncRegenerationButtons();
    }
}

/** 상세창 선택 이미지의 공통 재생성 경로 연결. */
async function regenerateSelectedImage(mode) {
    if (!selectedCacheImage || !selectedImageRegenerable) return;
    await regenerateImage(selectedCacheImage, mode);
}

/** 갤러리와 상세창의 공통 개별 삭제 및 목록 갱신. */
async function deleteCachedImage(image) {
    const imageId = image.id;
    if (cacheImageIndex.get(imageId)?.favorite || favoriteRequests.has("cache:" + imageId)) return;
    if (!queueConnected || updateRestarting || clearingCache || deletingImages.has(imageId) || regeneratingImages.has(imageId) || queueState.active?.id === imageId) return;
    deletingImages.add(imageId);
    syncRegenerationButtons();
    const status = getInput("cache-action-status");
    try {
        const response = await fetch(`/cache/image/${encodeURIComponent(imageId)}`, {
            method: "DELETE", headers: { "X-Naify-Action": "delete-image" }
        });
        if (!response.ok) throw new Error(await getResponseError(response));
        if (selectedCacheImage?.id === imageId) getInput("image-dialog").close();
        setCacheImages(cacheImages.filter(entry => entry.id !== imageId));
        unavailableRegeneration.delete(imageId);
        regeneratedImageVersions.delete(imageId);
        renderVisibleCache();
        const refreshed = await loadCacheGallery();
        if (refreshed === false) {
            showTemporaryStatus(status, "이미지 삭제 완료 · 목록 갱신 실패");
        }
    } catch (error) {
        await loadCacheGallery();
        const message = "삭제 결과 확인 실패: " + error.message;
        showTemporaryStatus(status, message, 7000);
        if (selectedCacheImage?.id === imageId) showTemporaryStatus(getInput("image-dialog-status"), message, 7000);
    } finally {
        deletingImages.delete(imageId);
        syncRegenerationButtons();
    }
}

/** 사용자 확인 후 전체 캐시 삭제. */
async function clearAllCache() {
    if (!queueConnected || updateRestarting || clearingCache || regeneratingImages.size || deletingImages.size) return;
    const confirmed = await askAction("이미지 전체 삭제", "생성된 이미지를 모두 삭제하시겠습니까?\n삭제된 이미지는 다음 요청 시 다시 생성됩니다.", {danger:true, confirm:"즐겨찾기 제외 전체 삭제", favorites:true});
    if (!confirmed || clearingCache || regeneratingImages.size || deletingImages.size || !queueConnected || updateRestarting) return;

    const statusElement = getInput("cache-action-status");
    clearingCache = true;
    syncRegenerationButtons();

    try {
        const response = await fetch("/cache?include_favorites=" + String(confirmed === "include-favorites"), {
            method: "DELETE",
            headers: { "X-Naify-Action": "clear-cache" }
        });
        if (!response.ok) {
            throw new Error(await getResponseError(response));
        }

        const result = await response.json();
        if (getInput("image-dialog").open) getInput("image-dialog").close();
        setCacheImages(confirmed === "include-favorites" ? [] : cacheImages.filter(image => image.favorite));
        unavailableRegeneration.clear();
        regeneratedImageVersions.clear();
        renderVisibleCache();
        const refreshed = await loadCacheGallery();
        const suffix = refreshed === false ? " · 목록 갱신 실패" : "";
        showTemporaryStatus(statusElement, `이미지 ${result.deleted_count}개 삭제 완료${suffix}`);
    } catch (error) {
        await loadCacheGallery();
        showTemporaryStatus(statusElement, `이미지 삭제 결과 확인 실패: ${error.message}`);
        console.error("[Naify] 캐시 삭제 실패:", error);
    } finally {
        clearingCache = false;
        syncRegenerationButtons();
    }
}

// 07. 생성 요청 및 로그 영역 조작.
/** 현재 생성 작업을 제외한 대기 요청 취소. */
async function cancelPendingGenerationRequests() {
    if (cancelBusy || !queueConnected || updateRestarting || queueState.count === 0) return;
    const confirmed = await askAction("대기 요청 취소", "대기 중인 이미지 생성 요청을 모두 취소하시겠습니까?\n현재 생성 중인 이미지는 계속 처리됩니다.", {danger:true, confirm:"대기 취소"});
    if (!confirmed || cancelBusy || !queueConnected || updateRestarting || queueState.count === 0) return;

    const statusElement = getInput("cancel-pending-status");
    cancelBusy = true;
    syncCancelButton();

    try {
        const response = await fetch("/queue/cancel_pending", {
            method: "POST",
            headers: { "X-Naify-Action": "cancel-pending" }
        });

        if (!response.ok) {
            throw new Error(await getResponseError(response));
        }

        const result = await response.json();
        showTemporaryStatus(statusElement, `대기 요청 ${result.cancelled_count}건을 취소했습니다.`);
    } catch (error) {
        showTemporaryStatus(statusElement, `대기 요청 취소 결과 확인 실패: ${error.message}`);
        console.error("[Naify] 대기 요청 취소 실패:", error);
    } finally {
        cancelBusy = false;
        syncCancelButton();
    }
}

// 로그 영역 높이 조절 손잡이.
/** 포인터 이벤트 기반 로그 영역 높이 조절. */
function enableLogResize() {
    const output = getInput("server-log-output");
    const handle = getInput("server-log-resize");
    const container = output.parentElement;

    handle.addEventListener("pointerdown", (event) => {
        if (event.button !== 0) return;
        event.preventDefault();

        const startY = event.clientY;
        const startHeight = container.offsetHeight;
        handle.setPointerCapture(event.pointerId);

        function onMove(moveEvent) {
            container.style.height = Math.max(160, startHeight + moveEvent.clientY - startY) + "px";
        }

        function onEnd() {
            handle.removeEventListener("pointermove", onMove);
            handle.removeEventListener("pointerup", onEnd);
            handle.removeEventListener("pointercancel", onEnd);
        }

        handle.addEventListener("pointermove", onMove);
        handle.addEventListener("pointerup", onEnd);
        handle.addEventListener("pointercancel", onEnd);
    });
}

// 08. 실제 대기열 상태 시각화.
let queueState = { active: null, waiting: [], count: 0, cache_revision: 0 };
const QUEUE_DISPLAY_LIMIT = 6;
let queueLayoutKey = null;
let queueConnected = false;
let cancelBusy = false;

/** 연결 상태와 대기 요청 존재 여부에 따른 취소 버튼 갱신. */
function syncCancelButton() {
    getInput("cancel-pending-button").disabled = cancelBusy || !queueConnected || updateRestarting || queueState.count === 0;
}

/** 서버의 생성 시작 시각을 기준으로 경과 시간 표시. */
function updateGenerationTimer() {
    if (!queueState.active || !queueConnected || document.hidden) return;
    const label = getInput("generation-queue-elapsed");
    if (!label) return;
    const elapsed = Math.max(0, Date.now() / 1000 - queueState.active.started_at);
    label.textContent = elapsed.toFixed(2) + "sec";
}

/** 현재 생성 작업과 실제 대기 요청의 슬롯 렌더링. */
function renderGenerationQueue() {
    const slots = getInput("generation-queue-slots");
    const summary = getInput("generation-queue-summary");
    const active = queueState.active;
    const count = Math.max(0, queueState.count);
    summary.textContent = active ? "생성 진행 중" : count ? "생성 대기" : "유휴 상태";
    getInput("overview-active").textContent = active ? "1" : "0";
    getInput("overview-active").classList.toggle("is-active", active !== null);
    getInput("overview-waiting").textContent = String(count);
    syncCancelButton();

    // 진행률 변경 시 동일한 DOM 유지 및 채움 애니메이션의 연속성 보장.
    const layoutKey = JSON.stringify([active?.id, active?.started_at, queueState.waiting]);
    if (layoutKey === queueLayoutKey) {
        if (active) {
            const running = slots.querySelector(".running");
            running.setAttribute("aria-valuenow", String(active.progress));
            running.querySelector(".generation-queue-fill").style.width = active.progress + "%";
        }
        updateGenerationTimer();
        return;
    }
    queueLayoutKey = layoutKey;

    const elements = [];
    if (active) {
        const running = document.createElement("div");
        running.className = "generation-queue-slot running";
        running.title = "생성 중: " + active.id;
        running.setAttribute("role", "progressbar");
        running.setAttribute("aria-valuemin", "0");
        running.setAttribute("aria-valuemax", "100");
        running.setAttribute("aria-valuenow", String(active.progress));
        running.setAttribute("aria-label", "이미지 " + active.id.slice(0, 6) + " 생성 진행률");
        const fill = document.createElement("div");
        fill.className = "generation-queue-fill";
        fill.style.width = active.progress + "%";
        const elapsed = document.createElement("span");
        elapsed.id = "generation-queue-elapsed";
        elapsed.className = "generation-queue-elapsed";
        running.append(fill, elapsed);
        elements.push(running);
    }

    const remainingSlots = Math.max(0, QUEUE_DISPLAY_LIMIT - elements.length);
    const visibleWaiting = Math.max(0, Math.min(count, count > remainingSlots ? remainingSlots - 1 : remainingSlots));
    for (let i = 0; i < visibleWaiting; i++) {
        const waiting = document.createElement("div");
        waiting.className = "generation-queue-slot waiting";
        const id = queueState.waiting[i] || "···";
        waiting.textContent = id.slice(0, 6);
        waiting.title = id === "···" ? "로그 기록 이전에 등록된 요청" : "대기 중: " + id;
        elements.push(waiting);
    }
    if (count > visibleWaiting) {
        const more = document.createElement("div");
        more.className = "generation-queue-slot waiting overflow";
        more.textContent = "+" + (count - visibleWaiting);
        elements.push(more);
    }
    if (!elements.length) {
        const empty = document.createElement("div");
        empty.className = "generation-queue-empty";
        empty.textContent = "대기 중인 이미지가 없습니다.";
        elements.push(empty);
    }
    slots.replaceChildren(...elements);
    updateGenerationTimer();
}

setInterval(updateGenerationTimer, 100);

// 09. SSE 연결 및 로그 전송.
let serverLogStream = null;
const CONNECTION_TIMEOUT_MS = 10000;
let connectionTimeout = null;
let lastRenderedId = 0;
let lastCacheRevision = null;

/** 현재 SSE 연결 종료. */
function closeServerLogs() {
    clearTimeout(connectionTimeout);
    connectionTimeout = null;
    if (serverLogStream !== null) {
        serverLogStream.close();
        serverLogStream = null;
    }
}

/** 서버 로그 문자열 표시 및 재연결 중복 제거. */
function renderServerLog(event) {
    const id = Number(event.lastEventId);
    if (Number.isSafeInteger(id) && id > 0 && id <= lastRenderedId) return;

    let log;
    try {
        log = JSON.parse(event.data);
    } catch (error) {
        console.error("[Naify] 잘못된 로그 데이터:", error);
        return;
    }

    const categories = ["server", "warning", "error", "success", "generation"];
    if (typeof log?.message !== "string" || !categories.includes(log.category)) return;
    const {message, category} = log;
    const output = getInput("server-log-output");
    const line = document.createElement("div");
    line.textContent = log.help ? message + " | " + log.help : message;
    if (log.important === true) {
        line.dataset.important = "true";
        getInput("log-alert").hidden = false;
        getInput("log-error-help").hidden = false;
    }
    line.dataset.category = category;
    line.className = "log-" + category;
    const filter = getInput("log-filter").value;
    line.hidden = filter !== "all" && filter !== category;
    output.appendChild(line);

    while (output.childElementCount > 300) {
        output.firstElementChild.remove();
    }

    if (Number.isSafeInteger(id) && id > 0) lastRenderedId = id;
    if (currentTab === "logs" && getInput("log-autoscroll").checked) output.scrollTop = output.scrollHeight;
}

/** 중요 오류 확인 및 현재 필터에서 오류 위치 표시. */
function acknowledgeImportantLog() {
    const indicator = getInput("log-alert");
    if (indicator.hidden) return false;
    indicator.hidden = true;

    const output = getInput("server-log-output");
    const latest = Array.from(output.children).findLast(line => line.dataset.important === "true");
    if (!latest) return false;
    if (latest.hidden) {
        getInput("log-filter").value = "error";
        applyLogFilter();
    }
    // 로그 창만 이동하고 Manager 전체 레이아웃의 스크롤은 보존.
    const offset = latest.getBoundingClientRect().top - output.getBoundingClientRect().top;
    output.scrollTop += offset - 12;
    return true;
}

/** 필터 선택에 따른 기존 로그 표시 갱신. */
function applyLogFilter() {
    const filter = getInput("log-filter").value;
    const output = getInput("server-log-output");
    for (const line of output.children) line.hidden = filter !== "all" && line.dataset.category !== filter;
    if (getInput("log-autoscroll").checked) output.scrollTop = output.scrollHeight;
}

/** 현재 필터에 표시되는 로그 복사. */
async function copyVisibleLogs() {
    const lines = Array.from(getInput("server-log-output").children).filter(line => !line.hidden);
    try {
        await navigator.clipboard.writeText(lines.map(line => line.textContent).join("\n"));
        showTemporaryStatus(getInput("log-action-status"), "로그 복사 완료");
    } catch (error) {
        showTemporaryStatus(getInput("log-action-status"), "로그 복사 실패");
    }
}

/** SSE 대기열 스냅샷의 필수 자료형과 값 범위 확인. */
function isValidQueueSnapshot(snapshot) {
    const active = snapshot?.active;
    const validActive = active === null || (
        typeof active?.id === "string"
        && Number.isFinite(active.started_at)
        && Number.isFinite(active.progress)
        && active.progress >= 0 && active.progress <= 100
    );
    const valid = validActive && Array.isArray(snapshot?.waiting)
        && snapshot.waiting.every(id => typeof id === "string")
        && Number.isInteger(snapshot.count) && snapshot.count === snapshot.waiting.length
        && Number.isInteger(snapshot.cache_revision) && snapshot.cache_revision >= 0;

    return valid;
}

/** 구조화된 대기열 스냅샷 반영 및 캐시 변경 감지. */
function receiveQueueSnapshot(event) {
    let snapshot;
    try {
        snapshot = JSON.parse(event.data);
        if (!isValidQueueSnapshot(snapshot)) throw new Error("잘못된 대기열 응답");
    } catch (error) {
        console.error("[Naify] 잘못된 대기열 데이터:", error);
        return;
    }

    const previousActive = queueState.active;
    const reconnected = !queueConnected;
    queueConnected = true;
    queueState = snapshot;
    renderGenerationQueue();
    syncLiveGeneration();
    syncTestControls();
    syncTestProgress();
    if (reconnected) syncRegenerationButtons();

    const finished = previousActive !== null && (snapshot.active === null ||
        previousActive.id !== snapshot.active.id || previousActive.started_at !== snapshot.active.started_at);
    if (finished || (lastCacheRevision !== null && snapshot.cache_revision !== lastCacheRevision)) {
        loadCacheGallery();
        if (currentTab === "test") loadTestCache();
    }
    lastCacheRevision = snapshot.cache_revision;
}

/** 실시간 로그 및 대기열 상태 SSE 연결. */
function connectServerLogs() {
    if (updateRestarting) return;
    closeServerLogs();
    const status = getInput("log-connection-status");
    const help = getInput("connection-help");
    setStatus(status, "● 연결 중...");
    help.hidden = true;
    const stream = new EventSource("/logs/stream");
    serverLogStream = stream;

    stream.onopen = () => {
        if (serverLogStream !== stream) return;
        clearTimeout(connectionTimeout);
        connectionTimeout = null;
        setStatus(status, "● 실행 중", "success");
        help.hidden = true;
        loadCacheGallery();
        if (currentTab === "test") loadTestCache();

        // 최초 동기화 실패 또는 재연결 이후 설정 복구.
        if (!settingsReady && !settingsBusy) {
            setSettingsBusy(true);
            refreshSettings().finally(() => setSettingsBusy(false));
        }
    };
    stream.onmessage = renderServerLog;
    stream.addEventListener("queue", receiveQueueSnapshot);
    stream.onerror = () => {
        if (serverLogStream !== stream) return;
        if (stream.readyState === EventSource.CLOSED) {
            clearTimeout(connectionTimeout);
            connectionTimeout = null;
            setStatus(status, "● 응답 없음", "error");
            help.hidden = false;
        } else if (connectionTimeout === null && help.hidden) {
            setStatus(status, "● 재연결 중...", "warning");
            connectionTimeout = setTimeout(() => {
                connectionTimeout = null;
                if (serverLogStream !== stream) return;
                setStatus(status, "● 응답 없음", "error");
                help.hidden = false;
            }, CONNECTION_TIMEOUT_MS);
        }
        queueConnected = false;
        syncTestControls();
        syncTestProgress();
        clearLiveGeneration();
        syncRegenerationButtons();
        cacheSummaryVersion += 1;
        cacheGalleryVersion += 1;
        cacheSize = null;
        updateCacheMeter();
        getInput("overview-active").textContent = "—";
        getInput("overview-active").classList.remove("is-active");
        getInput("overview-waiting").textContent = "—";
        getInput("generation-queue-summary").textContent = "마지막 상태";
        syncCancelButton();
    };
}

// 10. Windows 개발 빌드 업데이트 관리.
let updateBusy = false;
let updateAvailable = false;
let updateRestarting = false;
let updateProgressTimer = null;
let updateProgressToken = 0;

/** 시작 시 최신 빌드 자동 확인 및 수동 재확인 지원. */
async function checkForUpdate() {
    if (updateBusy || updateRestarting) return;
    const panel = getInput("update-panel");
    const status = getInput("update-status");
    const check = getInput("update-check");
    const install = getInput("update-install");
    updateBusy = true;
    updateAvailable = false;
    install.hidden = true;
    check.disabled = true;
    setStatus(status, "업데이트 확인 중...");
    try {
        const response = await fetch("/update", {cache:"no-store"});
        if (!response.ok) throw new Error(await getResponseError(response));
        const data = await response.json();
        if (data.supported !== true) {
            panel.hidden = true;
            return;
        }
        panel.hidden = false;
        getInput("update-version").textContent = data.current;
        updateAvailable = data.available === true;
        install.hidden = !updateAvailable;
        setStatus(status, updateAvailable
            ? "새 빌드 " + data.latest + " · " + (data.size / 1024 / 1024).toFixed(1) + " MB"
            : "최신 빌드 사용 중", updateAvailable ? "success" : "neutral");
    } catch (error) {
        panel.hidden = false;
        setStatus(status, "업데이트 확인 실패 · 다시 확인 가능", "warning");
    } finally {
        updateBusy = false;
        check.disabled = false;
        install.disabled = !updateAvailable;
    }
}

/** 실제 서버 다운로드 바이트에 따른 진행률 표시. */
async function pollUpdateProgress(token) {
    if (token !== updateProgressToken) return;
    const progress = getInput("update-progress");
    const status = getInput("update-status");
    try {
        const response = await fetch("/update/progress", {cache:"no-store"});
        if (!response.ok) throw new Error("Progress unavailable");
        const data = await response.json();
        if (token !== updateProgressToken) return;
        if (data.stage === "downloading" && Number.isFinite(data.received) && data.total > 0) {
            const percent = Math.max(0, Math.min(100, data.received / data.total * 100));
            progress.value = percent;
            setStatus(status, "다운로드 중 · " + percent.toFixed(1) + "%");
        } else if (data.stage === "verifying" || data.stage === "starting_helper") {
            progress.value = 100;
            setStatus(status, data.stage === "verifying" ? "무결성 검증 중..." : "교체 프로세스 시작 확인 중...");
        }
    } catch (error) {
        // 진행률 조회 실패와 설치 요청 결과의 분리.
    } finally {
        if (token === updateProgressToken) updateProgressTimer = setTimeout(() => pollUpdateProgress(token), 500);
    }
}

/** 검증 다운로드 후 기존 안전 종료 및 재실행 요청. */
async function installUpdate() {
    if (updateBusy || !updateAvailable || updateRestarting) return;
    if (!settingsReady || settingsBusy || countChangedFields() > 0) {
        setStatus(getInput("update-status"), "설정 저장 또는 되돌리기 후 업데이트 가능", "warning");
        return;
    }
    updateBusy = true;
    const install = getInput("update-install");
    const check = getInput("update-check");
    const status = getInput("update-status");
    install.disabled = true;
    check.disabled = true;
    setSettingsBusy(true);
    setStatus(status, "다운로드 및 무결성 검증 중...");
    const progress = getInput("update-progress");
    progress.hidden = false;
    progress.removeAttribute("value");
    const token = ++updateProgressToken;
    pollUpdateProgress(token);
    try {
        const response = await fetch("/update/install", {
            method:"POST", headers:{"X-Naify-Action":"install-update"}
        });
        if (!response.ok) throw new Error(await getResponseError(response));
        updateRestarting = true;
        closeServerLogs();
        syncTestControls();
        syncRegenerationButtons();
        syncCancelButton();
        progress.value = 100;
        setStatus(getInput("log-connection-status"), "● 재시작 중...", "warning");
        getInput("connection-help").hidden = true;
        setStatus(status, "대기열 완료 후 자동 재실행 · Naify가 다시 열리면 이 탭을 닫아주세요.", "success");
    } catch (error) {
        setStatus(status, "업데이트 실패: " + error.message, "error");
        progress.hidden = true;
    } finally {
        updateProgressToken += 1;
        clearTimeout(updateProgressTimer);
        updateBusy = false;
        if (!updateRestarting) {
            install.disabled = false;
            check.disabled = false;
            setSettingsBusy(false);
        }
    }
}

// 11. 독립 테스트 생성 및 테스트 이미지 관리.
const TEST_GENERATION_IDS = ["model", "width", "height", "steps", "prompt_guidance", "sampler", "prompt_guidance_rescale", "noise_schedule"];
const TEST_PROMPT_IDS = ["base_prompt", "negative_prompt"];
const TEST_SCENE_IDS = ["prompt", "char1", "char2", "char3"];
const TEST_PAGE_SIZE = 48;
let testInitialized = false;
let testPresetBusy = false;
let testDimension = "height";
const testRequests = new Map();
let testRequestSequence = 0;
let testDisplayedSequence = 0;
let testPreviewRevision = 0;
let testResultUrl = null;
let testResultImageId = null;
let testResultResolution = null;
let testCacheVersion = 0;
let testCacheImages = [];
let testCacheImageIndex = new Map();

/** 테스트 이미지 목록 및 ID별 인덱스의 동기화. */
function setTestCacheImages(images) {
    testCacheImages = images;
    testCacheImageIndex = new Map(images.map(image => [image.id, image]));
}
let testVisibleCount = TEST_PAGE_SIZE;
let testCacheBusy = false;
let testSelectedImage = null;
const testCompactQuery = window.matchMedia("(max-width: 900px)");
let testSettingsExpanded = !testCompactQuery.matches;

/** 입력값에 맞춘 단축 Markdown URL 예시 구성. */
function updateTestUrlExample() {
    const slots = TEST_SCENE_IDS.map(id => getInput("test-" + id).value);
    while (slots.length > 1 && slots[slots.length - 1] === "") slots.pop();
    const valid = slots[0].trim() !== "";
    if (!valid) slots[0] = "scene_prompt";
    // 슬롯 구분자와 URL 특수문자의 보존, 일반 쉼표 및 공백의 가독성 확보.
    const encoded = slots.map(value => encodeURIComponent(value.toWellFormed())
        .replace(/[!'()*]/g, char => "%" + char.charCodeAt(0).toString(16).toUpperCase())
        .replace(/%2C/g, ",").replace(/%20/g, "+"));
    const markdown = "![](" + imageOrigin + "/?" + encoded.join(";") + ")";
    getInput("test-url-preview").textContent = markdown;
    getInput("test-url-copy").disabled = !valid;
    getInput("test-url-hint").textContent = valid
        ? "첫 번째 슬롯에는 공통 장면, 다음 세 슬롯에는 캐릭터별 프롬프트를 넣어요."
        : "Prompt에 공통 장면을 입력하면 실제 슬롯 구조가 표시돼요.";
    setStatus(getInput("test-url-status"), "");
}

/** 테스트 생성 설정의 접기 상태와 현재 옵션 요약 갱신. */
function syncTestSettingsSummary() {
    const sampler = getInput("test-sampler");
    const samplerName = sampler.selectedOptions[0]?.textContent || sampler.value || "—";
    const width = getInput("test-width").value || "—";
    const height = getInput("test-height").value || "—";
    const steps = getInput("test-steps").value || "—";
    if (testResultResolution === null && Number(width) >= MIN_RESOLUTION && Number(height) >= MIN_RESOLUTION &&
        Number(width) % RESOLUTION_STEP === 0 && Number(height) % RESOLUTION_STEP === 0 &&
        Number(width) + Number(height) <= MAX_RESOLUTION_SUM) {
        setTestPreviewRatio(Number(width), Number(height));
    }
    getInput("test-settings-summary").textContent = width + " × " + height + " · " + steps + " steps · " + samplerName;
    getInput("test-settings-toggle").setAttribute("aria-expanded", String(testSettingsExpanded));
    getInput("test-generation-fields").hidden = !testSettingsExpanded;
    getInput("test-settings-summary").hidden = testSettingsExpanded;
}

/** 결과 영역의 종횡비 및 최대 높이 제한에 사용할 비율 설정. */
function setTestPreviewRatio(width, height) {
    if (!Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) return;
    const preview = getInput("test-result-card").querySelector(".test-result-preview");
    preview.style.setProperty("--test-preview-ratio", String(width / height));
}

/** 표시할 대기 또는 생성 요청의 해상도 스냅샷 적용. */
function showTestRequest(request) {
    testDisplayedSequence = request.sequence;
    testPreviewRevision = 0;
    testResultResolution = {width: request.width, height: request.height};
    setTestPreviewRatio(request.width, request.height);
    setTestResult(null);
}

/** 좁은 화면에서 생성 조작 영역만 본문 외부의 하단으로 이동. */
function syncTestResultPlacement() {
    const footer = getInput("test-actions-footer");
    const actions = getInput("test-generation-actions");
    const compact = testCompactQuery.matches;
    const target = compact ? footer : getInput("test-actions-home");
    if (actions.parentElement !== target) target.appendChild(actions);
    footer.hidden = currentTab !== "test" || !compact;
}

/** 테스트 입력 초기값과 조작 가능 상태 동기화. */
function syncTestControls() {
    const connected = queueConnected && !updateRestarting;
    const generate = getInput("test-generate");
    generate.disabled = !connected || !testInitialized;
    generate.textContent = testRequests.size > 0 ? "테스트 생성 추가" : "테스트 생성";
    const presetUnavailable = !connected || !savedFields || !settingsReady || settingsBusy || testPresetBusy;
    getInput("test-load-preset").disabled = presetUnavailable;
    getInput("test-export-preset").disabled = presetUnavailable || !testInitialized;
    getInput("test-cache-refresh").disabled = !connected || testCacheBusy;
    getInput("test-cache-clear").disabled = !connected || testCacheBusy || testCacheImages.length === 0;
    for (const item of getInput("test-cache-gallery").querySelectorAll("figure[data-test-image-id]")) {
        const image = testCacheImageIndex.get(item.dataset.testImageId);
        if (!image) continue;
        const favoriteButton = item.querySelector(".cache-favorite-button");
        if (favoriteButton) syncFavoriteButton(favoriteButton, image, true);
        for (const button of item.querySelectorAll("[data-test-action]")) {
            button.disabled = !connected || testCacheBusy || (button.dataset.testAction === "delete" && (image.favorite || favoriteRequests.has("test:" + image.id)));
        }
    }
    const resultAvailable = testResultImageId !== null && testCacheImageIndex.has(testResultImageId);
    getInput("test-result-open").disabled = !resultAvailable;
    syncFavoriteButton(getInput("test-image-favorite"), testSelectedImage, true);
    getInput("test-image-restore").disabled = !connected || testCacheBusy || testSelectedImage === null;
    getInput("test-image-delete").disabled = !connected || testCacheBusy || testSelectedImage === null ||
        testSelectedImage?.favorite === true || favoriteRequests.has("test:" + testSelectedImage?.id);
}

/** 저장된 프리셋의 복사본 또는 이미지 메타데이터의 선택값 반영. */
function setTestField(id, value) {
    const field = getInput("test-" + id);
    const normalized = String(value);
    if (field.tagName === "SELECT" && !Array.from(field.options).some(option => option.value === normalized)) {
        field.add(new Option(normalized, normalized));
    }
    field.value = normalized;
    field.removeAttribute("aria-invalid");
}

/** 영구 설정과 독립된 테스트 필드의 초기화 및 명시적 복원. */
function loadSavedTestSettings() {
    if (!savedFields) return;
    for (const id of [...TEST_GENERATION_IDS, ...TEST_PROMPT_IDS]) setTestField(id, savedFields[id]);
    testDimension = savedDimension;
    testInitialized = true;
    syncTestSettingsSummary();
    syncTestControls();
}

/** 활성 상태를 변경하지 않는 저장 프리셋 선택 및 테스트 입력 복사. */
async function loadTestPreset() {
    if (getInput("test-load-preset").disabled) return;
    const status = getInput("test-generation-status");
    testPresetBusy = true;
    syncTestControls();
    try {
        const response = await fetch("/presets", {cache: "no-store"});
        if (!response.ok) throw new Error(await getResponseError(response));
        const data = await response.json();
        if (!Array.isArray(data.names) || !data.names.every(name => typeof name === "string") ||
            !data.names.includes(data.active_preset)) throw new Error("잘못된 프리셋 목록");
        const names = [...data.names].sort((a, b) => a.localeCompare(b, "ko", {
            sensitivity: "variant", numeric: false
        }));
        const name = await askAction("프리셋 불러오기", "테스트 설정에 복사할 프리셋을 선택하세요.", {
            presets: names, selectedPreset: data.active_preset, confirm: "불러오기"
        });
        if (name === null) return;
        const presetResponse = await fetch("/presets/config?name=" + encodeURIComponent(name), {
            cache: "no-store", headers: {"X-Naify-Action": "read-preset"}
        });
        if (!presetResponse.ok) throw new Error(await getResponseError(presetResponse));
        const preset = await presetResponse.json();
        const valid = TEST_GENERATION_IDS.every(id => typeof preset.generation?.[id] ===
            (["model", "sampler", "noise_schedule"].includes(id) ? "string" : "number") &&
            (typeof preset.generation[id] !== "number" || Number.isFinite(preset.generation[id]))) &&
            TEST_PROMPT_IDS.every(id => typeof preset.prompt?.[id] === "string");
        if (!valid) throw new Error("잘못된 프리셋 설정");
        for (const id of TEST_GENERATION_IDS) setTestField(id, preset.generation[id]);
        for (const id of TEST_PROMPT_IDS) setTestField(id, preset.prompt[id]);
        testDimension = "height";
        testInitialized = true;
        syncTestSettingsSummary();
        showTemporaryStatus(status, "프리셋 불러오기 완료!");
    } catch (error) {
        setStatus(status, "프리셋 불러오기 실패: " + error.message, "error");
    } finally {
        testPresetBusy = false;
        syncTestControls();
    }
}

/** 테스트 설정의 활성 프리셋 편집 화면 복사 및 미저장 상태 유지. */
async function exportTestPreset() {
    if (getInput("test-export-preset").disabled) return;
    normalizeResolutionFields("test-", testDimension, true);
    const {data, invalid} = collectTestInput("");
    if (invalid) {
        testSettingsExpanded = true;
        syncTestSettingsSummary();
        invalid.focus();
        setStatus(getInput("test-generation-status"), "잘못된 숫자 입력값을 확인하세요.", "error");
        return;
    }
    const ids = [...TEST_GENERATION_IDS, ...TEST_PROMPT_IDS];
    const target = activePreset;
    const dirty = ids.some(id => getInput(id).value !== savedFields[id]);
    testPresetBusy = true;
    syncTestControls();
    try {
        if (dirty) {
            const confirmed = await askAction("프리셋으로 내보내기",
                "'" + target + "'의 저장되지 않은 생성 및 프롬프트 설정을 테스트 값으로 바꿀까요?\n설정 저장 전에는 실제 프리셋에 반영되지 않아요.",
                {confirm: "내보내기"});
            if (!confirmed) return;
        }
        if (!settingsReady || settingsBusy || activePreset !== target || !queueConnected || updateRestarting) return;
        for (const id of ids) {
            const field = getInput(id);
            const value = String(data.generation[id] ?? data.prompt_settings[id]);
            if (field.tagName === "SELECT" && !Array.from(field.options).some(option => option.value === value)) {
                field.add(new Option(value, value));
            }
            field.value = value;
            field.removeAttribute("aria-invalid");
        }
        lastEditedDimension = testDimension;
        selectTab("settings");
        resizeVisiblePrompt();
        syncDirtyState();
        showTemporaryStatus(getInput("save-status"), "'" + target + "' 편집 화면으로 내보냈어요. 설정 저장을 눌러 반영하세요.");
    } finally {
        testPresetBusy = false;
        syncTestControls();
    }
}

/** 입력한 테스트 값의 스냅샷 구성 및 수치 검증. */
function collectTestInput(token) {
    const generation = {};
    let invalid = null;
    for (const id of TEST_GENERATION_IDS) {
        const field = getInput("test-" + id);
        const numeric = field.type === "number";
        const value = numeric ? field.valueAsNumber : field.value;
        const valid = !numeric || (Number.isFinite(value) &&
            (!["width", "height", "steps"].includes(id) || Number.isSafeInteger(value)));
        field.setAttribute("aria-invalid", String(!valid));
        if (!valid && invalid === null) invalid = field;
        generation[id] = value;
    }
    const data = {
        token, generation,
        prompt_settings: Object.fromEntries(TEST_PROMPT_IDS.map(id => [id, getInput("test-" + id).value])),
        ...Object.fromEntries(TEST_SCENE_IDS.map(id => [id, getInput("test-" + id).value]))
    };
    const result = {data, invalid};

    return result;
}

/** 이전 이미지 URL 해제 및 최신 결과 표시. */
function setTestResult(blob, imageId = null) {
    const image = getInput("test-result-image");
    const open = getInput("test-result-open");
    open.hidden = true;
    image.removeAttribute("src");
    if (testResultUrl !== null) URL.revokeObjectURL(testResultUrl);
    testResultUrl = blob === null ? null : URL.createObjectURL(blob);
    testResultImageId = imageId;
    if (testResultUrl !== null) image.src = testResultUrl;
    open.hidden = testResultUrl === null;
    getInput("test-result-empty").hidden = testResultUrl !== null;
    syncTestControls();
}

/** 현재 테스트 요청에 해당하는 최신 중간 프리뷰만 반영. */
async function loadTestPreview(revision, token) {
    try {
        const response = await fetch("/generation/preview/" + revision, {
            cache: "no-store", headers: {"X-Naify-Action": "read-preview"}
        });
        if (!response.ok) return;
        const blob = await response.blob();
        const request = testRequests.get(token);
        if (testResultImageId === null && request?.sequence === testDisplayedSequence &&
            testPreviewRevision === revision && queueConnected &&
            queueState.active?.test_token === token) setTestResult(blob);
    } catch (error) {
        // 중간 프리뷰 오류와 최종 생성 결과의 분리.
    }
}

/** 공유 대기열에서 이 화면의 활성 테스트 요청 표시. */
function syncTestProgress() {
    const active = queueConnected && testRequests.has(queueState.active?.test_token) ? queueState.active : null;
    if (active === null) {
        if (testResultResolution === null) {
            const next = testRequests.values().next().value;
            if (next && next.sequence > testDisplayedSequence) showTestRequest(next);
        }
        return;
    }
    const request = testRequests.get(active.test_token);
    if (request.sequence > testDisplayedSequence) showTestRequest(request);
    if (request.sequence === testDisplayedSequence && active.preview_revision > 0 && active.preview_revision !== testPreviewRevision) {
        testPreviewRevision = active.preview_revision;
        loadTestPreview(testPreviewRevision, active.test_token);
    }
}

/** 임시 입력 스냅샷으로 신규 생성 요청 등록 및 순차 결과 표시. */
async function generateTestImage() {
    if (getInput("test-generate").disabled) return;
    const token = Array.from(crypto.getRandomValues(new Uint8Array(32)), byte => byte.toString(16).padStart(2, "0")).join("");
    normalizeResolutionFields("test-", testDimension, true);
    syncTestSettingsSummary();
    const {data, invalid} = collectTestInput(token);
    const status = getInput("test-generation-status");
    if (invalid) {
        testSettingsExpanded = true;
        syncTestSettingsSummary();
        invalid.focus();
        setStatus(status, "잘못된 숫자 입력값을 확인하세요.", "error");
        return;
    }
    const quality = getInput("test_webp_quality");
    const qualityValue = quality.valueAsNumber;
    const qualityValid = Number.isInteger(qualityValue) && qualityValue >= 1 && qualityValue <= 100;
    quality.setAttribute("aria-invalid", String(!qualityValid));
    if (!qualityValid) {
        quality.focus();
        setStatus(getInput("test-cache-action-status"), "WebP 압축 품질은 1~100의 정수로 입력하세요.", "error");
        return;
    }
    data.webp_quality = qualityValue;
    const sequence = ++testRequestSequence;
    const request = {sequence, width: data.generation.width, height: data.generation.height};
    const firstPending = testRequests.size === 0;
    testRequests.set(token, request);
    if (firstPending) showTestRequest(request);
    setStatus(status, "");
    syncTestControls();
    syncTestProgress();
    try {
        const response = await fetch("/test/generate", {
            method: "POST", headers: {
                "Content-Type": "application/json",
                "X-Naify-Action": "test-generate",
                "X-Naify-Resolution-Priority": testDimension
            }, body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await getResponseError(response));
        const blob = await response.blob();
        const imageId = response.headers.get("X-Naify-Image-Id");
        if (!/^[0-9a-f]{64}$/.test(imageId ?? "")) throw new Error("잘못된 이미지 ID");
        // 다음 작업의 중간 프리뷰를 이전 작업의 지연 응답으로 덮어쓰는 상황 방지.
        if (sequence >= testDisplayedSequence) {
            testDisplayedSequence = sequence;
            testPreviewRevision = 0;
            testResultResolution = {width: request.width, height: request.height};
            setTestPreviewRatio(request.width, request.height);
            setTestResult(blob, imageId);
        }
    } catch (error) {
        setStatus(status, "테스트 생성 실패: " + error.message, "error");
        if (sequence === testDisplayedSequence) {
            testResultResolution = null;
            setTestResult(null);
            syncTestSettingsSummary();
        }
    } finally {
        testRequests.delete(token);
        syncTestControls();
        syncTestProgress();
        if (currentTab === "test") loadTestCache();
    }
}

/** 테스트 캐시 전용 이미지 URL 구성. */
function getTestImageUrl(image) {
    const url = "/test-cache/image/" + encodeURIComponent(image.id) + "?v=" + encodeURIComponent(image.modified_at);
    return url;
}

/** 테스트 이미지 상세 모달 및 선택 상태 반영. */
function showTestImage(image) {
    testSelectedImage = image;
    getInput("test-image-preview").src = getTestImageUrl(image);
    setStatus(getInput("test-image-status"), "");
    const dialog = getInput("test-image-dialog");
    if (!dialog.open) dialog.showModal();
    syncTestControls();
}

/** 테스트 캐시 썸네일과 설정 불러오기 및 삭제 버튼 구성. */
function createTestImageCard(image) {
    const item = document.createElement("figure");
    item.dataset.testImageId = image.id;
    item.dataset.imageUrl = getTestImageUrl(image);
    const open = document.createElement("button");
    open.type = "button";
    open.className = "test-thumbnail-open";
    open.setAttribute("aria-label", "테스트 이미지 상세 보기");
    const preview = document.createElement("img");
    preview.loading = "lazy";
    preview.alt = "테스트 이미지";
    preview.src = item.dataset.imageUrl;
    preview.decoding = "async";
    open.appendChild(preview);
    open.addEventListener("click", () => {
        const current = testCacheImageIndex.get(image.id);
        if (current) showTestImage(current);
    });
    const actions = document.createElement("div");
    actions.className = "test-thumbnail-actions";
    const restore = document.createElement("button");
    restore.type = "button";
    restore.className = "cache-action-button";
    restore.textContent = "설정 불러오기";
    restore.dataset.testAction = "restore";
    restore.addEventListener("click", () => {
        const current = testCacheImageIndex.get(image.id);
        if (current) restoreTestImage(current);
    });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "cache-action-button";
    remove.dataset.testAction = "delete";
    remove.title = "이미지 삭제";
    remove.setAttribute("aria-label", "테스트 이미지 삭제");
    remove.appendChild(createCacheActionIcon("delete"));
    remove.addEventListener("click", () => {
        const current = testCacheImageIndex.get(image.id);
        if (current) deleteTestImage(current);
    });
    actions.append(restore, remove);
    const thumbnail = document.createElement("div");
    thumbnail.className = "test-favorite-thumbnail";
    thumbnail.append(open, createFavoriteButton(image, true));
    item.append(thumbnail, actions);

    return item;
}

/** 제한된 썸네일 묶음과 더 보기 버튼 표시. */
function renderTestCache() {
    const gallery = getInput("test-cache-gallery");
    const images = testCacheImages.slice(0, testVisibleCount);
    const existing = new Map(Array.from(gallery.querySelectorAll("figure[data-test-image-id]"),
        item => [item.dataset.testImageId, item]));
    const empty = gallery.querySelector(":scope > p");
    if (images.length === 0) {
        for (const item of existing.values()) item.remove();
        if (!empty) {
            const message = document.createElement("p");
            message.textContent = "생성된 테스트 이미지가 없습니다.";
            gallery.appendChild(message);
        }
    } else {
        empty?.remove();
        for (const [index, image] of images.entries()) {
            const previous = existing.get(image.id);
            const reusable = previous?.dataset.imageUrl === getTestImageUrl(image);
            const item = reusable ? previous : createTestImageCard(image);
            if (!reusable && previous) previous.remove();
            existing.delete(image.id);
            const position = gallery.children[index] ?? null;
            if (position !== item) gallery.insertBefore(item, position);
        }
        for (const item of existing.values()) item.remove();
    }
    getInput("test-cache-more").hidden = testVisibleCount >= testCacheImages.length;
    syncTestControls();
}

/** 테스트 캐시 목록과 독립적인 사용량 조회. */
async function loadTestCache() {
    if (currentTab !== "test") return;
    const version = ++testCacheVersion;
    const status = getInput("test-cache-status");
    try {
        const response = await fetch("/test-cache/status", {
            cache: "no-store", headers: {"X-Naify-Action": "read-test-cache"}
        });
        if (!response.ok) throw new Error(await getResponseError(response));
        const data = await response.json();
        if (version !== testCacheVersion || currentTab !== "test") return;
        if (!Array.isArray(data.images) || !Number.isFinite(data.cache_size) || data.cache_size < 0 ||
            !Number.isFinite(data.max_cache_size) || data.max_cache_size <= 0 ||
            !data.images.every(image => /^[0-9a-f]{64}$/.test(image.id) && Number.isFinite(image.modified_at))) {
            throw new Error("잘못된 이미지 목록");
        }
        setTestCacheImages(data.images);
        if (testSelectedImage !== null) testSelectedImage = testCacheImageIndex.get(testSelectedImage.id) ?? null;
        const ratio = data.cache_size / data.max_cache_size * 100;
        const meter = getInput("test-cache-meter");
        meter.setAttribute("aria-valuenow", String(Math.min(100, Math.round(ratio))));
        meter.classList.toggle("over-limit", ratio > 100);
        getInput("test-cache-meter-fill").style.width = Math.min(100, ratio) + "%";
        getInput("test-cache-usage").textContent = (data.cache_size / 1048576).toFixed(2) + " MB / " + (data.max_cache_size / 1048576) + " MB";
        setStatus(status, "테스트 이미지 " + data.images.length + "개");
        renderTestCache();
    } catch (error) {
        if (version === testCacheVersion && currentTab === "test") setStatus(status, "테스트 이미지 목록 조회 실패", "error");
    }
}

/** 이미지 생성 당시 설정만 테스트 입력으로 복원. */
async function restoreTestImage(image) {
    if (testCacheBusy || !queueConnected || updateRestarting) return;
    testCacheBusy = true;
    syncTestControls();
    const dialog = getInput("test-image-dialog");
    const status = dialog.open ? getInput("test-image-status") : getInput("test-cache-action-status");
    try {
        const response = await fetch("/test-cache/image/" + image.id + "/metadata", {
            cache: "no-store", headers: {"X-Naify-Action": "read-metadata"}
        });
        if (!response.ok) throw new Error(await getResponseError(response));
        const result = await response.json();
        const metadata = result.metadata;
        if (!result.available || !metadata ||
            !TEST_GENERATION_IDS.every(id => typeof metadata.generation?.[id] === (["model","sampler","noise_schedule"].includes(id) ? "string" : "number")) ||
            !TEST_PROMPT_IDS.every(id => typeof metadata.prompt_settings?.[id] === "string") ||
            !TEST_SCENE_IDS.every(id => typeof metadata[id] === "string")) throw new Error("생성 당시 설정 없음");
        for (const id of TEST_GENERATION_IDS) setTestField(id, metadata.generation[id]);
        for (const id of TEST_PROMPT_IDS) setTestField(id, metadata.prompt_settings[id]);
        for (const id of TEST_SCENE_IDS) setTestField(id, metadata[id]);
        getInput("test-characters").open = TEST_SCENE_IDS.slice(1).some(id => metadata[id] !== "");
        testDimension = "height";
        testInitialized = true;
        syncTestSettingsSummary();
        updateTestUrlExample();
        if (dialog.open) dialog.close();
        selectTab("test");
        getInput("dashboard-content").scrollTop = 0;
        showTemporaryStatus(getInput("test-generation-status"), "이미지 설정 불러오기 완료!");
    } catch (error) {
        showTemporaryStatus(status, "설정 불러오기 실패: " + error.message);
    } finally {
        testCacheBusy = false;
        syncTestControls();
    }
}

/** 테스트 이미지 개별 또는 전체 삭제 및 목록 갱신. */
async function deleteTestImage(image = null) {
    if (testCacheBusy || !queueConnected || updateRestarting) return;
    if (image !== null && (testCacheImageIndex.get(image.id)?.favorite || favoriteRequests.has("test:" + image.id))) return;
    const confirmed = image === null ? await askAction("테스트 이미지 전체 삭제", "테스트 이미지를 모두 삭제하시겠습니까?", {danger:true, confirm:"즐겨찾기 제외 전체 삭제", favorites:true}) : true;
    if (!confirmed) return;
    if (testCacheBusy || !queueConnected || updateRestarting) return;
    testCacheBusy = true;
    syncTestControls();
    const dialog = getInput("test-image-dialog");
    const status = dialog.open ? getInput("test-image-status") : getInput("test-cache-action-status");
    try {
        const response = await fetch(image === null ? "/test-cache?include_favorites=" + String(confirmed === "include-favorites") : "/test-cache/image/" + image.id, {
            method: "DELETE", headers: {"X-Naify-Action": image === null ? "clear-test-cache" : "delete-test-image"}
        });
        if (!response.ok) throw new Error(await getResponseError(response));
        if (dialog.open) dialog.close();
        showTemporaryStatus(getInput("test-cache-action-status"), "테스트 이미지 삭제 완료");
        await loadTestCache();
    } catch (error) {
        showTemporaryStatus(status, "테스트 이미지 삭제 실패: " + error.message);
    } finally {
        testCacheBusy = false;
        syncTestControls();
    }
}

/** 테스트 프롬프트 탭 및 독립 생성·캐시 조작 이벤트 연결. */
function initializeTestGeneration() {
    for (const tab of PROMPT_TABS) {
        const button = getInput("test-prompt-tab-" + tab);
        const select = (name, focus = false) => {
            for (const candidate of PROMPT_TABS) {
                const selected = candidate === name;
                const target = getInput("test-prompt-tab-" + candidate);
                target.setAttribute("aria-selected", String(selected));
                target.tabIndex = selected ? 0 : -1;
                getInput("test-prompt-panel-" + candidate).hidden = !selected;
                if (selected && focus) target.focus();
            }
        };
        button.addEventListener("click", () => select(tab));
        button.addEventListener("keydown", event => {
            if (!["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
            event.preventDefault();
            select(event.key === "Home" ? "base" : event.key === "End" ? "nega" : tab === "base" ? "nega" : "base", true);
        });
    }
    initializeResolutionControls("test-", dimension => { testDimension = dimension; }, syncTestSettingsSummary);
    for (const id of TEST_GENERATION_IDS.filter(id => id !== "width" && id !== "height")) {
        getInput("test-" + id).addEventListener("input", () => {
            getInput("test-" + id).removeAttribute("aria-invalid");
            syncTestSettingsSummary();
        });
    }
    getInput("test-swap-resolution").addEventListener("click", () => {
        const width = getInput("test-width");
        const height = getInput("test-height");
        [width.value, height.value] = [height.value, width.value];
        testDimension = testDimension === "width" ? "height" : "width";
        normalizeResolutionFields("test-", testDimension, true);
        syncTestSettingsSummary();
    });
    getInput("test-settings-toggle").addEventListener("click", () => {
        testSettingsExpanded = !testSettingsExpanded;
        syncTestSettingsSummary();
    });
    testCompactQuery.addEventListener("change", () => {
        testSettingsExpanded = !testCompactQuery.matches;
        syncTestSettingsSummary();
        syncTestResultPlacement();
    });
    for (const id of TEST_SCENE_IDS) getInput("test-" + id).addEventListener("input", updateTestUrlExample);
    getInput("test-url-copy").addEventListener("click", async () => {
        const status = getInput("test-url-status");
        try {
            await navigator.clipboard.writeText(getInput("test-url-preview").textContent);
            showTemporaryStatus(status, "예시 Markdown 복사 완료");
        } catch (error) {
            showTemporaryStatus(status, "복사 실패 · 예시를 직접 선택해 복사해 주세요.");
        }
    });
    syncTestSettingsSummary();
    updateTestUrlExample();
    syncTestResultPlacement();
    getInput("test-load-preset").addEventListener("click", loadTestPreset);
    getInput("test-export-preset").addEventListener("click", exportTestPreset);
    getInput("test-generate").addEventListener("click", generateTestImage);
    getInput("test_webp_quality").addEventListener("input", () => {
        getInput("test_webp_quality").removeAttribute("aria-invalid");
        setStatus(getInput("test-cache-action-status"), "");
    });
    getInput("test-result-image").addEventListener("load", () => {
        const image = getInput("test-result-image");
        if (testResultImageId === null || image.src !== testResultUrl || !image.naturalWidth || !image.naturalHeight) return;
        testResultResolution = {width: image.naturalWidth, height: image.naturalHeight};
        setTestPreviewRatio(image.naturalWidth, image.naturalHeight);
    });
    getInput("test-result-open").addEventListener("click", () => {
        const image = testCacheImageIndex.get(testResultImageId);
        if (image) showTestImage(image);
    });
    getInput("test-image-favorite").addEventListener("click", () => {
        if (testSelectedImage) toggleCacheFavorite(testSelectedImage, true);
    });
    getInput("test-cache-refresh").addEventListener("click", loadTestCache);
    getInput("test-cache-clear").addEventListener("click", () => deleteTestImage());
    getInput("test-cache-more").addEventListener("click", () => {
        testVisibleCount += TEST_PAGE_SIZE;
        renderTestCache();
    });
    const dialog = getInput("test-image-dialog");
    getInput("test-image-close").addEventListener("click", () => dialog.close());
    getInput("test-image-restore").addEventListener("click", () => {
        if (testSelectedImage) restoreTestImage(testSelectedImage);
    });
    getInput("test-image-delete").addEventListener("click", () => {
        if (testSelectedImage) deleteTestImage(testSelectedImage);
    });
    dialog.addEventListener("close", () => {
        testSelectedImage = null;
        getInput("test-image-preview").removeAttribute("src");
        syncTestControls();
    });
}

// 12. 서버 포트 상태 및 화면 초기화.
let imageOrigin = "http://127.0.0.1:8000";
let tutorialPromptTemplate = "";
let portPollBusy = false;

/** 실제 바인딩 상태에 맞춘 복사 프롬프트 및 테스트 URL 갱신. */
function applyImageOrigin() {
    if (tutorialPromptTemplate) getInput("tutorial-prompt").value = tutorialPromptTemplate.replace("http://127.0.0.1/", imageOrigin + "/");
    updateTestUrlExample();
}

/** 80번 포트 복구 상태 조회 및 안전한 8000번 대체 주소 제공. */
async function refreshServerPort() {
    if (portPollBusy || updateRestarting) return;
    portPollBusy = true;
    const status = getInput("overview-port-status");
    try {
        const response = await fetch("/server/status", {cache: "no-store"});
        if (!response.ok) throw new Error("Port status unavailable");
        const data = await response.json();
        const compact = data.compact_available === true;
        const nextOrigin = compact ? "http://127.0.0.1" : "http://127.0.0.1:8000";
        const changed = imageOrigin !== nextOrigin;
        imageOrigin = nextOrigin;
        setStatus(status, compact ? "이미지 포트 80 · 정상" :
            "80번 포트 사용 불가 · 8000번 사용 중" + (data.compact_error ? " (" + data.compact_error + ")" : ""), compact ? "success" : "warning");
        getInput("tutorial-port-note").hidden = compact;
        if (changed) applyImageOrigin();
    } catch (error) {
        const changed = imageOrigin !== "http://127.0.0.1:8000";
        imageOrigin = "http://127.0.0.1:8000";
        setStatus(status, "포트 상태 확인 실패 · 8000번 주소 사용", "warning");
        getInput("tutorial-port-note").hidden = false;
        if (changed) applyImageOrigin();
    } finally {
        portPollBusy = false;
    }
}

window.addEventListener("pagehide", closeServerLogs);
window.addEventListener("pageshow", (event) => {
    if (event.persisted) connectServerLogs();
});

for (const id of ["image-dialog-favorite", "test-image-favorite"]) {
    getInput(id).appendChild(createCacheActionIcon("favorite"));
}
initializeActionDialog();
initializeDialogDismissal();
initializeTestGeneration();
initializeTabs();
initializeDashboard();
initializePromptTabs();
initializeSettingsCollapse();
getInput("swap-resolution").addEventListener("click", swapResolution);
initializeResolutionControls("", dimension => { lastEditedDimension = dimension; }, syncDirtyState);
for (const id of SETTING_IDS) getInput(id).addEventListener("input", () => {
    getInput(id).removeAttribute("aria-invalid");
    syncDirtyState();
});
new ResizeObserver(updateSaveSpace).observe(getInput("save-button").closest(".save-actions"));
getInput("revert-settings").addEventListener("click", revertSettings);
getInput("reload-settings").addEventListener("click", async () => {
    if (settingsBusy) return;
    setSettingsBusy(true);
    try {
        await refreshSettings();
    } finally {
        setSettingsBusy(false);
    }
});
document.addEventListener("keydown", event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        if (document.querySelector("dialog[open]")) return;
        if (!getInput("save-button").closest(".save-actions").hidden && !getInput("save-button").disabled) {
            if (onboardingStep === "prompt") saveConfig(getInput("onboarding-save-status"));
            else if (!onboardingStep) saveConfig();
        }
    }
});
getInput("cache-sort").addEventListener("change", () => {
    renderVisibleCache();
    syncImageNavigation();
});
initializeCacheColumns();
initializeGalleryPagination();
getInput("image-prev").addEventListener("click", () => navigateImage(-1));
getInput("image-next").addEventListener("click", () => navigateImage(1));
getInput("copy-metadata").addEventListener("click", async () => {
    try {
        await navigator.clipboard.writeText(getInput("image-metadata").textContent);
        showTemporaryStatus(getInput("image-dialog-status"), "메타데이터 복사 완료");
    } catch (error) {
        showTemporaryStatus(getInput("image-dialog-status"), "메타데이터 복사 실패");
    }
});
getInput("log-filter").addEventListener("change", applyLogFilter);
getInput("copy-logs").addEventListener("click", copyVisibleLogs);
getInput("log-autoscroll").addEventListener("change", applyLogFilter);
getInput("save-button").addEventListener("click", () => saveConfig());
getInput("preset-select").addEventListener("change", () => managePreset("activate"));
getInput("preset-create").addEventListener("click", () => managePreset("create"));
getInput("preset-rename").addEventListener("click", () => managePreset("rename"));
getInput("preset-delete").addEventListener("click", () => managePreset("delete"));
getInput("image-dialog-close").addEventListener("click", () => getInput("image-dialog").close());
getInput("image-dialog-favorite").addEventListener("click", () => {
    const image = cacheImageIndex.get(selectedCacheImage?.id);
    if (image) toggleCacheFavorite(image);
});
getInput("image-dialog").addEventListener("close", () => {
    imageDialogVersion += 1;
    selectedCacheImage = null;
    selectedImageRegenerable = false;
});
getInput("image-regenerate-original").addEventListener("click", () => regenerateSelectedImage("original"));
getInput("image-regenerate-current").addEventListener("click", () => regenerateSelectedImage("current"));
getInput("image-delete").addEventListener("click", () => {
    if (selectedCacheImage) deleteCachedImage(selectedCacheImage);
});
for (const [id, action] of [
    ["action-close", "close"],
    ["tutorial-close", "close"],
    ["faq-close", "close"],
    ["test-image-close", "close"],
    ["test-cache-refresh", "original"],
    ["test-cache-clear", "delete"],
    ["image-dialog-close", "close"],
    ["update-check", "original"],
    ["preset-create", "create"],
    ["preset-rename", "rename"],
    ["preset-delete", "delete"],
    ["image-regenerate-original", "original"],
    ["image-regenerate-current", "current"],
    ["image-delete", "delete"],
    ["legend-original", "original"],
    ["legend-current", "current"],
    ["legend-delete", "delete"],
    ["refresh-cache", "original"],
    ["clear-cache", "delete"]
]) {
    getInput(id).prepend(createCacheActionIcon(action));
}
getInput("image-dialog-copy").addEventListener("click", async () => {
    try {
        await navigator.clipboard.writeText(getInput("image-dialog-path").value);
        showTemporaryStatus(getInput("image-dialog-status"), "경로를 복사했습니다.");
    } catch (error) {
        showTemporaryStatus(getInput("image-dialog-status"), "경로 복사에 실패했습니다.");
    }
});
getInput("save-api-key").addEventListener("click", saveApiKey);
getInput("refresh-cache").addEventListener("click", loadCacheGallery);
getInput("clear-cache").addEventListener("click", clearAllCache);
getInput("cancel-pending-button").addEventListener("click", cancelPendingGenerationRequests);
setSettingsBusy(true);
refreshSettings().finally(() => setSettingsBusy(false));
initializeTutorial();
initializeOnboarding();
loadApiKeyStatus().then(data => {
    if (data?.configured !== false || onboardingStep || document.querySelector("dialog[open]")) return;
    try {
        if (localStorage.getItem(onboardingStorageKey)) return;
    } catch {
        // 저장소 접근 제한 시 현재 실행에서 안내 제공.
    }
    showOnboardingStep("key");
});
refreshServerPort();
setInterval(refreshServerPort, 3000);
getInput("update-check").addEventListener("click", checkForUpdate);
getInput("update-install").addEventListener("click", installUpdate);
checkForUpdate();
connectServerLogs();
enableLogResize();
