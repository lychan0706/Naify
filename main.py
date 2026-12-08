"""Naify의 FastAPI 앱, HTTP 라우팅 및 실행 진입점."""

import asyncio
import json
import os
import ctypes
import re
import sys
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus
from uuid import UUID, uuid4
from hashlib import sha256

import fastapi
import httpx
from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from core import naify_api_work, naify_cache, naify_image_fetcher, naify_updater
from core.naify_config import (
    GenerationConfig, GenerationPrompt, NaifyConfig, NaifyConfigStore, NaifySecrets, PresetConfig,
    load_config_store, load_secrets, save_config_store, save_secrets
)
from core.naify_file_io import storage_http_error
from core.naify_logger import print_log, wait_for_logs
from core.naify_paths import DATA_DIR, WEB_DIR, ensure_data_dirs
from core.naify_regeneration import read_regeneration_metadata
from core.naify_server import MANAGER_ORIGIN, begin_shutdown, open_manager, run_server, watch_manager


@asynccontextmanager
async def lifespan(app: fastapi.FastAPI) -> AsyncIterator[None]:
    """사용자 설정 초기화, Worker 시작 및 Manager 수명주기 관리."""
    global naify_preset_store, naify_config, naify_secrets

    startup_stage = "data directories"
    try:
        ensure_data_dirs()
        with config_lock:
            startup_stage = "config.json"
            preset_store = load_config_store()
            config = preset_store.active_config()
            startup_stage = "secrets.json"
            secrets = load_secrets()

            naify_preset_store = preset_store
            naify_config = config
            naify_secrets = secrets
    except (OSError, ValueError, RecursionError) as exc:
        # 손상 파일 보존 및 설정 원문과 인증 정보의 Traceback 노출 방지.
        message = f"Startup failed | {startup_stage} | {type(exc).__name__}"
        print_log(content=message)
        raise RuntimeError(message) from None

    app.state.shutting_down = False
    app.state.active_requests = 0
    app.state.manager_streams = {}
    app.state.manager_disconnected_at = None
    app.state.api_key_status = await asyncio.to_thread(
        naify_api_work.validate_api_key, naify_secrets.nai_api_key
    )
    print_log(content=f"API key | {app.state.api_key_status}")

    worker_thread = naify_image_fetcher.start_generation_worker(trim_current_cache)
    app.state.generation_worker = worker_thread

    manager_timer = threading.Timer(1.0, open_manager)
    manager_timer.daemon = True
    manager_timer.start()
    watchdog = asyncio.create_task(watch_manager(app))

    try:
        yield
    finally:
        manager_timer.cancel()
        watchdog.cancel()
        try:
            await watchdog
        except asyncio.CancelledError:
            pass
        await asyncio.to_thread(naify_image_fetcher.stop_generation_worker, worker_thread)


# FastAPI 앱 및 기본 상태.
app = fastapi.FastAPI(debug=False, lifespan=lifespan)

app.state.shutting_down = False
app.state.active_requests = 0
app.state.request_condition = threading.Condition()
app.state.manager_streams = {}
app.state.manager_disconnected_at = None


@app.exception_handler(OSError)
async def handle_storage_error(request: Request, error: OSError) -> JSONResponse:
    """파일 시스템 오류 응답 공통화 및 민감한 파일 경로 노출 방지."""
    http_error = storage_http_error(error)
    await run_in_threadpool(
        print_log, content=f"Storage error | HTTP {http_error.status_code} | {type(error).__name__}"
    )
    response = JSONResponse(
        status_code=http_error.status_code,
        content={"detail": http_error.detail}
    )

    return response


app.mount(
    "/static",
    StaticFiles(directory=WEB_DIR),
    name="static"
)

app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=[
        "127.0.0.1",
        "127.1",
        "localhost"
    ]
)


# 파일 접근은 lifespan에서 수행하고 import 시 메모리 기본값만 구성.
config_lock = threading.RLock()
naify_preset_store = NaifyConfigStore()
naify_config: NaifyConfig = naify_preset_store.active_config()
naify_secrets: NaifySecrets = NaifySecrets()


def trim_current_cache() -> None:
    """설정 갱신과 동일한 잠금 내 최신 용량 정책 적용."""
    with config_lock:
        naify_cache.trim_cache(naify_config.cache)


def snapshot_settings() -> tuple[NaifyConfig, NaifySecrets]:
    """이미지 요청에 사용할 설정 및 인증 정보의 일관된 스냅샷 반환."""
    with config_lock:
        settings = (
            naify_config.model_copy(deep=True),
            naify_secrets.model_copy(deep=True)
        )

    return settings


def verify_manager_request(request: Request, action: str | None = None) -> None:
    """Manager Origin 및 필요한 작업 헤더 검증."""
    if request.headers.get("origin") != MANAGER_ORIGIN:
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")

    if action is not None and request.headers.get("x-naify-action") != action:
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")


def validate_image_id(image_id: str) -> None:
    """임의 파일 경로 접근 방지를 위한 SHA-256 이미지 ID 검증."""
    if re.fullmatch(r"[0-9a-f]{64}", image_id) is None:
        raise fastapi.HTTPException(status_code=400, detail="Invalid image ID")


def require_cached_image(image_id: str, *, test: bool = False) -> bytes:
    """이미지 ID 검증 및 존재하는 캐시 이미지 반환."""
    validate_image_id(image_id)
    image_bytes = (
        naify_cache.get_image_from_cache(image_id, test=True)
        if test else naify_cache.get_image_from_cache(image_id)
    )
    if image_bytes is None:
        raise fastapi.HTTPException(status_code=404, detail="Cached image not found")

    return image_bytes


@contextmanager
def track_active_request(
    app: fastapi.FastAPI,
    shutdown_status_code: int = 503
) -> Iterator[None]:
    """안전 종료를 위한 이미지 요청 등록 및 완료 시 등록 해제."""
    with app.state.request_condition:
        if app.state.shutting_down:
            raise fastapi.HTTPException(
                status_code=shutdown_status_code,
                detail="Server is shutting down"
            )
        app.state.active_requests += 1

    try:
        yield
    finally:
        with app.state.request_condition:
            app.state.active_requests -= 1
            app.state.request_condition.notify_all()


# HTTP 라우트.
@app.get("/")
async def home(request: Request) -> fastapi.Response:
    """Manager 반환 또는 단축 URL 이미지 요청 처리."""
    query = request.scope.get("query_string", b"")
    if not query:
        if request.headers.get("host") != "127.0.0.1:8000":
            return RedirectResponse(MANAGER_ORIGIN + "/", status_code=307)
        response = FileResponse(WEB_DIR / "index.html")
        return response

    # 인코딩된 세미콜론을 보존하기 위한 디코딩 이전 슬롯 분리.
    parts = query.split(b";")
    if len(parts) > 4:
        raise fastapi.HTTPException(status_code=422, detail="At most three character prompts are supported")
    prompts = [unquote_plus(part.decode("utf-8", errors="replace")) for part in parts]
    if not prompts[0].strip():
        raise fastapi.HTTPException(status_code=422, detail="Prompt is required")
    prompts.extend([""] * (4 - len(prompts)))
    prompt, char1, char2, char3 = prompts
    response = await get_image(prompt, char1, char2, char3)

    return response


@app.get("/tutorial/status")
def tutorial_status() -> dict[str, bool]:
    return {"seen": (DATA_DIR / "overlay-tour.seen").is_file()}


@app.post("/tutorial/seen")
def mark_tutorial_seen(request: Request) -> dict[str, bool]:
    verify_manager_request(request)
    (DATA_DIR / "overlay-tour.seen").touch()
    return {"seen": True}


@app.get("/server/status")
def get_server_status() -> dict[str, Any]:
    """현재 이미지 요청 포트 및 바인딩 오류 정보 반환."""
    compact = getattr(app.state, "compact_available", False)
    response = {
        "compact_available": compact,
        "compact_error": getattr(app.state, "compact_error", None),
        "image_origin": "http://127.0.0.1" if compact else MANAGER_ORIGIN
    }
    return response


def disconnect_manager(app: fastapi.FastAPI, tab: UUID, connection: object) -> None:
    """오래된 스트림의 종료가 새 연결까지 제거하지 않도록 한다."""
    if app.state.manager_streams.get(tab) is not connection:
        return
    del app.state.manager_streams[tab]
    if not app.state.manager_streams:
        app.state.manager_disconnected_at = time.monotonic()


@app.post("/manager/closed", status_code=204)
async def manager_closed(request: Request, tab: UUID) -> fastapi.Response:
    verify_manager_request(request)
    connection = request.app.state.manager_streams.get(tab)
    if connection is not None:
        disconnect_manager(request.app, tab, connection)
    return fastapi.Response(status_code=204)


@app.get("/logs/stream")
async def stream_logs(request: Request, tab: UUID | None = None) -> StreamingResponse:
    """실시간 로그 및 구조화된 대기열 상태 SSE 전송."""
    async def generate_events() -> AsyncIterator[str]:
        """Manager 연결 추적, 로그 전송 및 상태 스냅샷 생성."""
        app = request.app
        key = tab or uuid4()
        connection = object()
        app.state.manager_streams[key] = connection
        app.state.manager_disconnected_at = None
        last_seen_id = 0
        previous_snapshot = None
        try:
            while (not app.state.shutting_down and app.state.manager_streams.get(key) is connection
                   and not await request.is_disconnected()):
                # 생성 중 프리뷰 및 진행률의 짧은 갱신 주기.
                if previous_snapshot and previous_snapshot["active"] is not None:
                    new_logs = await asyncio.to_thread(wait_for_logs, last_seen_id, 0.2)
                else:
                    new_logs = await asyncio.to_thread(wait_for_logs, last_seen_id)
                if app.state.shutting_down:
                    break

                for log_id, log in new_logs:
                    last_seen_id = log_id
                    yield f"id: {log_id}\ndata: {json.dumps(log, ensure_ascii=False)}\n\n"

                # 로그 문자열과 대기열 표시의 의존성 제거.
                snapshot = naify_image_fetcher.get_queue_snapshot()
                if snapshot != previous_snapshot:
                    previous_snapshot = snapshot
                    yield f"event: queue\ndata: {json.dumps(snapshot)}\n\n"

                if not new_logs:
                    yield ": heartbeat\n\n"
        finally:
            disconnect_manager(app, key, connection)

    log_stream = StreamingResponse(
        generate_events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"}
    )

    return log_stream


@app.get("/config")
def get_config() -> NaifyConfig:
    """현재 활성 설정의 복사본 반환."""
    with config_lock:
        config = naify_config.model_copy(deep=True)

    return config


@app.put("/config")
def update_config(config: NaifyConfig, request: Request) -> None:
    """해상도 보정 및 활성 프리셋의 설정 저장."""
    verify_manager_request(request)
    preferred = request.headers.get("x-naify-resolution-priority", "height")
    config.generation.fit_resolution("width" if preferred == "width" else "height")
    with config_lock:
        updated_store = naify_preset_store.model_copy(deep=True)
        updated_store.update_active(config)
        commit_presets(updated_store)
        try:
            naify_cache.trim_cache(naify_config.cache)
        except OSError as exc:
            print_log(content=f"Warning | cache trim failed | {type(exc).__name__}")

    print_log(content="Config saved")


@app.get("/presets")
def list_presets() -> dict[str, str | list[str]]:
    """활성 프리셋 이름 및 전체 프리셋 목록 반환."""
    with config_lock:
        presets = {
            "active_preset": naify_preset_store.active_preset,
            "names": list(naify_preset_store.presets)
        }

    return presets


@app.get("/presets/config")
def get_preset_config(name: str, request: Request) -> PresetConfig:
    """활성 프리셋 변경 없이 지정된 프리셋의 독립 복사본 반환."""
    if request.headers.get("x-naify-action") != "read-preset":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")
    with config_lock:
        if name not in naify_preset_store.presets:
            raise fastapi.HTTPException(status_code=404, detail="Preset not found")
        preset = naify_preset_store.presets[name].model_copy(deep=True)

    return preset


class PresetName(BaseModel):
    """프리셋 생성 및 이름 변경 요청 본문."""

    name: str


def check_preset_name(name: str) -> str:
    """프리셋 이름의 공백 정리 및 길이 검증."""
    normalized_name = name.strip()
    if not normalized_name or len(normalized_name) > 60 or any(ord(c) < 32 or c in "/\\" for c in normalized_name) or normalized_name in (".", ".."):
        raise fastapi.HTTPException(status_code=400, detail="Invalid preset name")

    return normalized_name


def commit_presets(store: NaifyConfigStore) -> None:
    """config_lock 보유 상태에서 설정 파일 저장 및 활성 상태 교체."""
    global naify_preset_store, naify_config
    save_config_store(store)
    naify_preset_store = store
    naify_config = store.active_config()


@app.post("/presets", status_code=201)
def create_preset(data: PresetName, request: Request) -> dict[str, str]:
    """활성 프리셋의 독립 복사본 생성."""
    verify_manager_request(request, "manage-preset")
    name = check_preset_name(data.name)
    with config_lock:
        if name in naify_preset_store.presets:
            raise fastapi.HTTPException(status_code=409, detail="Preset already exists")
        store = naify_preset_store.model_copy(deep=True)
        store.presets[name] = store.presets[store.active_preset].model_copy(deep=True)
        commit_presets(store)
    response = {"name": name}

    return response


@app.post("/presets/example", status_code=201)
def create_example_preset(request: Request) -> dict[str, str]:
    """예시 그림체를 새 프리셋으로 저장하고 활성화한다."""
    verify_manager_request(request, "manage-preset")
    with config_lock:
        store = naify_preset_store.model_copy(deep=True)
        name = "예시 그림체"
        suffix = 2
        while name in store.presets:
            name = f"예시 그림체 {suffix}"
            suffix += 1
        example = store.presets[store.active_preset].model_copy(deep=True)
        example.prompt.base_prompt = "masterpiece, best quality, very aesthetic, incredibly absurdres, highly detailed"
        example.prompt.negative_prompt = (
            "text, logo, watermark, too many watermarks, blank page, text-only page, reference, username, signature, "
            "artist collaboration, variant set, large variant set, 4koma, 2koma, toon (style), chibi, turnaround, "
            "film grain, monochrome, dithering, halftone, screentones, dated, old, 1990s (style), mutation, "
            "deformed, distorted, disfigured, artistic error, distorted anatomy, anatomical structure error, "
            "asymmetrical face, unnatural hair, bad eyes, cloudy eyes, blank eyes, bad proportions, bad limb, "
            "extra digits, fewer digits, bad legs, extra legs, amputee, distorted composition, bad perspective, "
            "multiple views, negative space, animation error, chromatic aberration, disorganized colors, scan artifacts, "
            "jpeg artifacts, vertical lines, vertical banding, worst quality, bad quality, lowres, blurry, upscaled, "
            "fewer details, unfinished, incomplete, amateur, cheesy, unsatisfactory, inadequate, deficient, subpar, "
            "poor, displeasing, very displeasing, bad illustration, bad portrait, sketch"
        )
        store.presets[name] = example
        store.active_preset = name
        commit_presets(store)
    return {"name": name}


@app.put("/presets")
@app.put("/presets/{name}")
def rename_preset(name: str, data: PresetName, request: Request) -> dict[str, str]:
    """프리셋 순서와 활성 상태를 보존하는 이름 변경."""
    verify_manager_request(request, "manage-preset")
    new_name = check_preset_name(data.name)
    with config_lock:
        if name not in naify_preset_store.presets:
            raise fastapi.HTTPException(status_code=404, detail="Preset not found")
        if new_name != name and new_name in naify_preset_store.presets:
            raise fastapi.HTTPException(status_code=409, detail="Preset already exists")
        store = naify_preset_store.model_copy(deep=True)
        store.presets = {new_name if key == name else key: value for key, value in store.presets.items()}
        if store.active_preset == name:
            store.active_preset = new_name
        commit_presets(store)
    response = {"name": new_name}

    return response


@app.delete("/presets")
@app.delete("/presets/{name}")
def delete_preset(name: str, request: Request) -> dict[str, str]:
    """마지막 프리셋을 보존하는 프리셋 삭제."""
    verify_manager_request(request, "manage-preset")
    with config_lock:
        if name not in naify_preset_store.presets:
            raise fastapi.HTTPException(status_code=404, detail="Preset not found")
        if len(naify_preset_store.presets) == 1:
            raise fastapi.HTTPException(status_code=409, detail="Cannot delete last preset")
        store = naify_preset_store.model_copy(deep=True)
        del store.presets[name]
        if store.active_preset == name:
            store.active_preset = next(iter(store.presets))
        commit_presets(store)
    response = {"active_preset": store.active_preset}

    return response


@app.post("/presets/activate")
@app.post("/presets/{name}/activate")
def activate_preset(name: str, request: Request) -> dict[str, str]:
    """지정된 프리셋 활성화."""
    verify_manager_request(request, "manage-preset")
    with config_lock:
        if name not in naify_preset_store.presets:
            raise fastapi.HTTPException(status_code=404, detail="Preset not found")
        store = naify_preset_store.model_copy(deep=True)
        store.active_preset = name
        commit_presets(store)
    response = {"active_preset": name}

    return response


@app.get("/secrets/status")
def get_secrets_status() -> dict[str, bool | str]:
    """API 키 원문을 제외한 등록 및 인증 상태 반환."""
    with config_lock:
        secrets_status = {
            "configured": bool(naify_secrets.nai_api_key),
            "validation": getattr(app.state, "api_key_status", "unchecked")
        }

    return secrets_status


@app.put("/secrets")
def update_secrets(secrets: NaifySecrets, request: Request) -> None:
    """신규 API 키 검증 성공 시 인증 정보 교체."""
    global naify_secrets

    verify_manager_request(request)
    validation = naify_api_work.validate_api_key(secrets.nai_api_key)
    if validation == "invalid":
        raise fastapi.HTTPException(status_code=401, detail="Invalid NovelAI API key")
    if validation != "valid":
        raise fastapi.HTTPException(status_code=503, detail="Could not verify NovelAI API key")

    with config_lock:
        save_secrets(secrets)
        naify_secrets = secrets
        app.state.api_key_status = "valid"

    print_log(content="API key saved")


# 캐시 갤러리 조회 및 관리.
@app.get("/generation/preview/{revision}")
def get_generation_preview(revision: int, request: Request) -> fastapi.Response:
    """Manager 전용 활성 생성 프리뷰 조회 및 브라우저 캐시 방지."""
    if request.headers.get("x-naify-action") != "read-preview":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")
    preview = naify_image_fetcher.get_generation_preview(revision)
    if preview is None:
        raise fastapi.HTTPException(status_code=404, detail="Generation preview expired")

    image_bytes, media_type = preview
    response = fastapi.Response(
        content=image_bytes, media_type=media_type,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    )

    return response


@app.get("/cache/summary")
def get_cache_summary() -> dict[str, int]:
    """이미지 목록 구성 없는 상단 캐시 용량 조회."""
    response = {"cache_size": naify_cache.get_cache_size()}

    return response


@app.get("/cache/status")
def get_cache_status() -> dict[str, Any]:
    """현재 캐시 목록 및 사용 용량 반환."""
    cache_status = naify_cache.get_cache_status()

    return cache_status


@app.get("/cache/image/{image_id}")
def get_cached_image(image_id: str) -> fastapi.Response:
    """캐시 갤러리용 WebP 이미지 응답 반환."""
    image_bytes = require_cached_image(image_id)
    response = fastapi.Response(
        content=image_bytes,
        media_type="image/webp",
        headers={"Cache-Control": "no-store"}
    )

    return response


@app.get("/cache/image/{image_id}/regeneration")
def get_regeneration_status(image_id: str) -> dict[str, bool]:
    """캐시 이미지의 재생성 가능 여부 반환."""
    image_bytes = require_cached_image(image_id)
    response = {"available": read_regeneration_metadata(image_bytes) is not None}

    return response


@app.get("/cache/image/{image_id}/metadata")
@app.get("/test-cache/image/{image_id}/metadata")
def get_cached_image_metadata(image_id: str, request: Request) -> dict[str, Any]:
    """Manager 전용 생성 당시 프롬프트와 설정 조회."""
    if request.headers.get("x-naify-action") != "read-metadata":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")

    test = request.url.path.startswith("/test-cache/")
    image_bytes = require_cached_image(image_id, test=True) if test else require_cached_image(image_id)
    saved = read_regeneration_metadata(image_bytes)
    metadata = None
    if saved is not None:
        metadata = {
            "prompt": saved["prompt"],
            "char1": saved["char1"],
            "char2": saved["char2"],
            "char3": saved["char3"],
            "generation": saved["config"].generation.model_dump(mode="json"),
            "prompt_settings": saved["config"].prompt.model_dump(mode="json")
        }

    response = {"available": metadata is not None, "metadata": metadata}

    return response


@app.post("/cache/image/{image_id}/regenerate/{mode}")
async def regenerate_cached_image(image_id: str, mode: str, request: Request) -> dict[str, bool | str]:
    """
    원본 또는 현재 설정을 이용한 캐시 이미지 강제 재생성.

    Args:
        image_id: 기존 캐시 이미지 ID.
        mode: original 또는 current 재생성 모드.
        request: Manager HTTP 요청.

    Returns:
        재생성 성공 여부 및 유지된 이미지 ID.
    """
    verify_manager_request(request, "regenerate-image")
    validate_image_id(image_id)
    if mode not in ("original", "current"):
        raise fastapi.HTTPException(status_code=400, detail="Invalid regeneration mode")

    with track_active_request(app, shutdown_status_code=409):
        image_bytes = await run_in_threadpool(require_cached_image, image_id)
        saved = await run_in_threadpool(read_regeneration_metadata, image_bytes)
        if saved is None:
            raise fastapi.HTTPException(
                status_code=409,
                detail="This cached image has no Naify regeneration metadata"
            )

        config, secrets = await run_in_threadpool(snapshot_settings)
        if mode == "original":
            # 생성 및 프롬프트 설정만 원본으로 복원, 캐시 정책은 현재 설정 유지.
            config.generation = saved["config"].generation
            config.prompt = saved["config"].prompt

        await run_in_threadpool(print_log, image_id, f"Regenerate | {mode}")
        await naify_image_fetcher.fetch_image(
            image_id=image_id,
            secrets=secrets,
            config=config,
            prompt=saved["prompt"],
            worker_thread=app.state.generation_worker,
            char1=saved["char1"],
            char2=saved["char2"],
            char3=saved["char3"],
            force_regeneration=True
        )
        response = {"regenerated": True, "image_id": image_id}

    return response


class CacheFavoriteInput(BaseModel):
    """이미지 즐겨찾기 설정 요청."""

    favorite: bool


@app.put("/cache/image/{image_id}/favorite")
@app.put("/test-cache/image/{image_id}/favorite")
def update_cache_favorite(image_id: str, data: CacheFavoriteInput, request: Request) -> dict[str, bool]:
    """Manager 요청에 따른 캐시 이미지 즐겨찾기 설정."""
    verify_manager_request(request, "set-favorite")
    validate_image_id(image_id)
    test = request.url.path.startswith("/test-cache/")
    exists = naify_cache.set_cache_favorite(image_id, data.favorite, test=test)
    if not exists:
        raise fastapi.HTTPException(status_code=404, detail="Cached image not found")
    response = {"favorite": data.favorite}

    return response


@app.delete("/cache")
def delete_all_cache(request: Request, include_favorites: bool = False) -> dict[str, int]:
    """Manager 요청에 따른 전체 캐시 삭제."""
    verify_manager_request(request, "clear-cache")
    deleted_count = naify_cache.clear_cache(include_favorites=include_favorites)
    response = {"deleted_count": deleted_count}

    return response


@app.delete("/cache/image/{image_id}")
def delete_cached_image(image_id: str, request: Request) -> dict[str, bool]:
    """Manager 요청에 따른 개별 캐시 이미지 삭제."""
    verify_manager_request(request, "delete-image")
    validate_image_id(image_id)
    try:
        deleted = naify_cache.delete_image_from_cache(image_id)
    except naify_cache.FavoriteImageError as exc:
        raise fastapi.HTTPException(status_code=409, detail="Favorite image is protected") from exc
    if not deleted:
        raise fastapi.HTTPException(status_code=404, detail="Cached image not found")

    response = {"deleted": True}

    return response


@app.post("/queue/cancel_pending")
def cancel_pending_generation_requests(request: Request) -> dict[str, int]:
    """현재 생성 작업을 제외한 대기 요청 일괄 취소."""
    verify_manager_request(request, "cancel-pending")
    with app.state.request_condition:
        if app.state.shutting_down:
            raise fastapi.HTTPException(status_code=409, detail="Server is shutting down")

        cancelled_count = naify_image_fetcher.cancel_pending_requests()

    response = {"cancelled_count": cancelled_count}

    return response


class TestGenerationInput(BaseModel):
    """저장된 프리셋과 독립적인 테스트 생성 입력."""

    token: str
    generation: GenerationConfig
    prompt_settings: GenerationPrompt
    webp_quality: int | None = Field(default=None, ge=1, le=100)
    prompt: str = ""
    char1: str = ""
    char2: str = ""
    char3: str = ""


@app.post("/test/generate")
async def generate_test_image(data: TestGenerationInput, request: Request) -> fastapi.Response:
    """임시 설정 스냅샷 기반 테스트 생성 및 독립 캐시 저장."""
    verify_manager_request(request, "test-generate")
    validate_image_id(data.token)
    with track_active_request(app):
        config, secrets = await run_in_threadpool(snapshot_settings)
        config.generation = data.generation.model_copy(deep=True)
        config.prompt = data.prompt_settings.model_copy(deep=True)
        if data.webp_quality is not None:
            config.cache.test_webp_quality = data.webp_quality
        preferred = request.headers.get("x-naify-resolution-priority", "height")
        config.generation.fit_resolution("width" if preferred == "width" else "height")
        image_id = sha256(uuid4().bytes).hexdigest()
        image_bytes = await naify_image_fetcher.fetch_image(
            image_id=image_id, secrets=secrets, config=config,
            prompt=data.prompt, worker_thread=app.state.generation_worker,
            char1=data.char1, char2=data.char2, char3=data.char3,
            test_token=data.token
        )
        response = fastapi.Response(
            content=image_bytes, media_type="image/webp",
            headers={"Cache-Control": "no-store", "X-Naify-Image-Id": image_id}
        )

    return response


@app.get("/test-cache/status")
def get_test_cache_status(request: Request) -> dict[str, Any]:
    """일반 이미지와 분리된 테스트 이미지 목록 및 용량 제한 반환."""
    if request.headers.get("x-naify-action") != "read-test-cache":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")
    status = naify_cache.get_cache_status(test=True)
    response = {**status, "max_cache_size": naify_cache.TEST_CACHE_MAX_SIZE}

    return response


@app.get("/test-cache/image/{image_id}")
def get_test_cached_image(image_id: str) -> fastapi.Response:
    """테스트 캐시 이미지 조회."""
    image_bytes = require_cached_image(image_id, test=True)
    response = fastapi.Response(
        content=image_bytes, media_type="image/webp",
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    )

    return response


@app.delete("/test-cache/image/{image_id}")
def delete_test_cached_image(image_id: str, request: Request) -> dict[str, bool]:
    """테스트 이미지 개별 삭제."""
    verify_manager_request(request, "delete-test-image")
    validate_image_id(image_id)
    try:
        deleted = naify_cache.delete_image_from_cache(image_id, test=True)
    except naify_cache.FavoriteImageError as exc:
        raise fastapi.HTTPException(status_code=409, detail="Favorite image is protected") from exc
    if not deleted:
        raise fastapi.HTTPException(status_code=404, detail="Cached image not found")
    response = {"deleted": True}

    return response


@app.delete("/test-cache")
def clear_test_cached_images(request: Request, include_favorites: bool = False) -> dict[str, int]:
    """일반 캐시에 영향 없는 테스트 캐시 전체 삭제."""
    verify_manager_request(request, "clear-test-cache")
    deleted_count = naify_cache.clear_cache(test=True, include_favorites=include_favorites)
    response = {"deleted_count": deleted_count}

    return response


@app.get("/get_image")
async def get_image(prompt: str, char1: str = "", char2: str = "", char3: str = "") -> fastapi.Response:
    """
    프롬프트 기반 캐시 조회 또는 생성 후 WebP 응답 반환.

    Args:
        prompt: 공통 프롬프트.
        char1: 첫 번째 캐릭터 프롬프트.
        char2: 두 번째 캐릭터 프롬프트.
        char3: 세 번째 캐릭터 프롬프트.

    Returns:
        캐시 또는 생성 결과의 WebP HTTP 응답.
    """
    with track_active_request(app):
        image_id = naify_image_fetcher.make_image_id(prompt, char1, char2, char3)
        config, secrets = await run_in_threadpool(snapshot_settings)
        image_bytes = await naify_image_fetcher.fetch_image(
            image_id=image_id,
            secrets=secrets,
            config=config,
            prompt=prompt,
            worker_thread=app.state.generation_worker,
            char1=char1,
            char2=char2,
            char3=char3
        )
        requested_webp = fastapi.Response(
            content=image_bytes,
            media_type="image/webp"
        )

    return requested_webp


@app.get("/update")
def get_update_status() -> dict[str, Any]:
    """현재 개발 빌드 및 최신 업데이트 확인."""
    current = naify_updater.get_current_build()
    response: dict[str, Any] = {"supported": current is not None, "available": False}
    if current is None:
        return response
    response["current"] = current.version or current.commit[:7]
    try:
        update = naify_updater.check_for_update(current)
    except (httpx.HTTPError, ValueError) as exc:
        raise fastapi.HTTPException(status_code=502, detail="Update check failed") from exc

    if update is not None:
        response.update({
            "available": True, "latest": update.build.version or update.build.commit[:7], "size": update.size
        })

    return response


@app.get("/update/progress")
def get_update_progress() -> dict[str, str | int]:
    """업데이트 다운로드의 실제 수신 바이트 조회."""
    response = naify_updater.get_update_progress()

    return response


@app.post("/update/install")
def install_update(request: Request) -> dict[str, str]:
    """고정 업데이트 채널 다운로드 및 안전 종료 요청."""
    verify_manager_request(request, "install-update")
    current = naify_updater.get_current_build()
    if current is None:
        raise fastapi.HTTPException(status_code=409, detail="Automatic update unavailable")
    with track_active_request(app, shutdown_status_code=409):
        if not naify_updater.update_lock.acquire(blocking=False):
            raise fastapi.HTTPException(status_code=409, detail="Update already in progress")
        try:
            if naify_updater.pending_update is not None:
                raise fastapi.HTTPException(status_code=409, detail="Update already staged")
            naify_updater.log_update(f"Update requested | current {current.commit[:7]}", reset=True)
            naify_updater.set_update_progress("checking")
            update = naify_updater.check_for_update(current)
            if update is None:
                raise fastapi.HTTPException(status_code=409, detail="No newer build available")
            print_log(content=f"Update | downloading {update.build.commit[:7]}")
            plan = naify_updater.download_update(update, Path(sys.executable).resolve())
            naify_updater.set_update_progress("starting_helper", update.size, update.size)
            naify_updater.start_update_helper(plan)
            naify_updater.pending_update = plan
            naify_updater.set_update_progress("restarting", update.size, update.size)
            naify_updater.log_update("Graceful shutdown requested")
            begin_shutdown(request.app, "Shutdown | update ready")
        except (httpx.HTTPError, ValueError, OSError) as exc:
            naify_updater.log_update(f"Update failed | {naify_updater.describe_update_error(exc)}")
            naify_updater.set_update_progress("failed")
            raise fastapi.HTTPException(status_code=502, detail="Update failed; see update.log and update-helper.log") from exc
        finally:
            if naify_updater.pending_update is None:
                naify_updater.set_update_progress("idle")
            naify_updater.update_lock.release()

    response = {"message": "Update verified; restarting after queued requests"}

    return response


@app.post("/shutdown")
def request_shutdown(request: Request) -> dict[str, str]:
    """외부 제어용 Manager 안전 종료 요청 처리."""
    verify_manager_request(request)
    if not begin_shutdown(request.app, "Shutdown | requested"):
        raise fastapi.HTTPException(status_code=409, detail="Shutdown already requested")

    response = {"message": "Server shutdown requested"}

    return response


def run() -> None:
    """Naify 서버 실행 및 업데이트 종료 단계 기록."""
    try:
        run_server(app)
        if not getattr(app.state.uvicorn_server, "started", False):
            raise RuntimeError("Naify server startup failed")
    except (Exception, SystemExit) as exc:
        message = f"Naify startup failed | {type(exc).__name__} | {getattr(exc, 'errno', '')}"
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            (DATA_DIR / "startup-error.log").write_text(message, encoding="utf-8")
        except OSError:
            pass
        if os.name == "nt" and getattr(sys, "frozen", False) and not os.environ.get("CI") and not os.environ.get("NAIFY_UPDATE_STARTUP_READY"):
            ctypes.windll.user32.MessageBoxW(None, "Naify를 시작하지 못했습니다. 8000번 포트 점유, 설정 파일 및 데이터 폴더 권한을 확인해 주세요. startup-error.log를 참고하세요.", "Naify", 0x10)
        raise
    finally:
        if naify_updater.pending_update is not None:
            naify_updater.log_update("Server stopped; exiting application process")


if __name__ == "__main__":
    run()
