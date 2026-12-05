# import
import fastapi
import threading
import re
import asyncio
import json
import time
from urllib.parse import unquote_plus
from contextlib import asynccontextmanager
from fastapi import Request
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from fastapi.responses import StreamingResponse
from fastapi import Request

from core import naify_image_fetcher, naify_cache, naify_api_work
from core.naify_regeneration import read_regeneration_metadata
from core.naify_config import NaifySecrets, NaifyConfig, PresetConfig, load_config_store, save_config_store, save_secrets, load_secrets
from core.naify_utility import open_manager, shutdown_server, print_log
from core.naify_paths import ensure_data_dirs, WEB_DIR
from core.naify_utility import wait_for_logs


@asynccontextmanager
async def lifespan(app: fastapi.FastAPI):
    app.state.api_key_status = await asyncio.to_thread(
        naify_api_work.validate_api_key, naify_secrets.nai_api_key
    )
    print_log(content=f"NovelAI API key status: {app.state.api_key_status}")

    worker_thread = threading.Thread(
        target=naify_image_fetcher.generation_request_queue_processor,
        daemon=True
    )

    app.state.generation_worker = worker_thread
    worker_thread.start()

    threading.Timer(1.0, open_manager).start()

    app.state.manager_connections = {}
    app.state.manager_disconnected_at = None
    watchdog = asyncio.create_task(watch_manager(app))
    try:
        yield
    finally:
        watchdog.cancel()
        try:
            await watchdog
        except asyncio.CancelledError:
            pass


async def watch_manager(app: fastapi.FastAPI):
    while not app.state.shutting_down:
        await asyncio.sleep(0.5)
        disconnected_at = app.state.manager_disconnected_at
        if (not app.state.manager_connections
                and disconnected_at is not None
                and time.monotonic() - disconnected_at >= 1):
            print_log(content=f"Manager shutdown watchdog | elapsed={time.monotonic() - disconnected_at:.3f}s")
            if begin_shutdown(app, "Manager disconnected; automatic shutdown"):
                return


# FastAPI 앱 생성 및 설정
app = fastapi.FastAPI(debug=False, lifespan=lifespan)

app.state.shutting_down = False
app.state.active_requests = 0
app.state.request_condition = threading.Condition()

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


# 경로 초기화 및 Config 가져오기
ensure_data_dirs()

config_lock = threading.RLock()
naify_preset_store = load_config_store()
naify_config: NaifyConfig = naify_preset_store.active_config()
naify_secrets: NaifySecrets = load_secrets()


# 라우트 선언
@app.get("/")
def home(request: Request) -> fastapi.Response:
    query = request.scope.get("query_string", b"")
    if not query:
        return FileResponse(WEB_DIR / "index.html")

    parts = query.split(b";")
    if len(parts) > 4:
        raise fastapi.HTTPException(status_code=422, detail="At most three character prompts are supported")
    prompts = [unquote_plus(part.decode("utf-8", errors="replace")) for part in parts]
    if not prompts[0].strip():
        raise fastapi.HTTPException(status_code=422, detail="Prompt is required")
    prompts.extend([""] * (4 - len(prompts)))
    return get_image(*prompts)


@app.get("/logs/stream")
async def stream_logs(request: Request):
    async def generate_events():
        app = request.app
        manager_id = request.query_params.get("manager_id") or str(id(request))
        connection = object()
        app.state.manager_connections[manager_id] = connection
        app.state.manager_disconnected_at = None
        print_log(content=f"Manager SSE connected | id={manager_id} | active={len(app.state.manager_connections)}")
        last_seen_id = 0
        try:
            while (not app.state.shutting_down
                   and app.state.manager_connections.get(manager_id) is connection
                   and not await request.is_disconnected()):
                new_logs = await asyncio.to_thread(wait_for_logs, last_seen_id)
                if app.state.shutting_down:
                    break
                for log_id, log in new_logs:
                    last_seen_id = log_id
                    yield f"id: {log_id}\ndata: {json.dumps(log, ensure_ascii=False)}\n\n"
                if not new_logs:
                    yield ": heartbeat\n\n"
        finally:
            print_log(content=f"Manager SSE ended | id={manager_id} | t={time.monotonic():.3f}")
            if app.state.manager_connections.get(manager_id) is connection:
                del app.state.manager_connections[manager_id]
                if not app.state.manager_connections:
                    app.state.manager_disconnected_at = time.monotonic()

    log_stream = StreamingResponse(
        generate_events(),
        media_type="text/event-stream"
    )
    return log_stream

@app.post("/manager/disconnect", status_code=204)
async def manager_disconnect(request: Request, manager_id: str):
    print_log(content=f"Manager beacon received | id={manager_id} | origin={request.headers.get('origin')} | t={time.monotonic():.3f}")
    if request.headers.get("origin") != "http://127.0.0.1:8000":
        print_log(content="Manager beacon rejected | invalid origin")
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")
    state = request.app.state
    matched = state.manager_connections.pop(manager_id, None) is not None
    print_log(content=f"Manager beacon processed | matched={matched} | active={len(state.manager_connections)}")
    if matched:
        if not state.manager_connections:
            state.manager_disconnected_at = time.monotonic()
    return fastapi.Response(status_code=204)


@app.get("/config")
def get_config() -> NaifyConfig:

    with config_lock:
        config = naify_config.model_copy(deep=True)

    return config


@app.put("/config")
def update_config(config: NaifyConfig, request: Request) -> None:
    global naify_config, naify_preset_store

    preferred = request.headers.get("x-naify-resolution-priority", "height")
    config.generation.fit_resolution(preferred)
    with config_lock:
        updated_store = naify_preset_store.model_copy(deep=True)
        updated_store.update_active(config)
        save_config_store(updated_store)
        naify_preset_store = updated_store
        naify_config = config
    naify_cache.trim_cache(config.cache)

    print_log(content="config updated")

    return


@app.get("/presets")
def list_presets() -> dict:
    with config_lock:
        return {"active_preset": naify_preset_store.active_preset,
                "names": list(naify_preset_store.presets)}


class PresetName(BaseModel):
    name: str


def check_preset_name(name: str) -> str:
    name = name.strip()
    if not name or len(name) > 60 or any(c in name for c in "\r\n\t"):
        raise fastapi.HTTPException(status_code=400, detail="Invalid preset name")
    return name


def verify_preset_action(request: Request) -> None:
    if request.headers.get("origin") != "http://127.0.0.1:8000" or request.headers.get("x-naify-action") != "manage-preset":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")


def commit_presets(store) -> None:
    global naify_preset_store, naify_config
    save_config_store(store)
    naify_preset_store = store
    naify_config = store.active_config()


@app.post("/presets", status_code=201)
def create_preset(data: PresetName, request: Request) -> dict:
    verify_preset_action(request)
    name = check_preset_name(data.name)
    with config_lock:
        if name in naify_preset_store.presets:
            raise fastapi.HTTPException(status_code=409, detail="Preset already exists")
        store = naify_preset_store.model_copy(deep=True)
        store.presets[name] = PresetConfig.model_validate(store.presets[store.active_preset].model_dump())
        commit_presets(store)
    return {"name": name}


@app.put("/presets/{name}")
def rename_preset(name: str, data: PresetName, request: Request) -> dict:
    verify_preset_action(request)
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
    return {"name": new_name}


@app.delete("/presets/{name}")
def delete_preset(name: str, request: Request) -> dict:
    verify_preset_action(request)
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
    return {"active_preset": store.active_preset}


@app.post("/presets/{name}/activate")
def activate_preset(name: str, request: Request) -> dict:
    verify_preset_action(request)
    with config_lock:
        if name not in naify_preset_store.presets:
            raise fastapi.HTTPException(status_code=404, detail="Preset not found")
        store = naify_preset_store.model_copy(deep=True)
        store.active_preset = name
        commit_presets(store)
    return {"active_preset": name}


@app.get("/secrets/status")
def get_secrets_status() -> dict:
    
    is_configured = bool(naify_secrets.nai_api_key)
    
    secrets_status = {
        "configured": is_configured,
        "validation": getattr(app.state, "api_key_status", "unchecked")
    }

    return secrets_status


@app.put("/secrets")
def update_secrets(secrets: NaifySecrets, request: Request) -> None:

    origin : str | None = request.headers.get("origin")

    if origin != "http://127.0.0.1:8000":
        raise fastapi.HTTPException(
            status_code=403,
            detail="Forbidden"
        )

    global naify_secrets

    validation = naify_api_work.validate_api_key(secrets.nai_api_key)
    if validation == "invalid":
        raise fastapi.HTTPException(status_code=401, detail="Invalid NovelAI API key")
    if validation != "valid":
        raise fastapi.HTTPException(status_code=503, detail="Could not verify NovelAI API key")

    save_secrets(secrets)
    naify_secrets = secrets
    app.state.api_key_status = "valid"

    print_log(content="secrets updated")

    return


# 캐시 갤러리에서 사용하는 읽기 전용 엔드포인트.
@app.get("/cache/status")
def get_cache_status() -> dict:
    return naify_cache.get_cache_status()


@app.get("/cache/image/{image_id}")
def get_cached_image(image_id: str) -> fastapi.Response:
    # 이미지 ID는 SHA-256 해시로만 구성되며, 임의의 파일 경로를 허용하지 않는다.
    if re.fullmatch(r"[0-9a-f]{64}", image_id) is None:
        raise fastapi.HTTPException(status_code=400, detail="Invalid image ID")

    image_bytes = naify_cache.get_image_from_cache(image_id)
    if image_bytes is None:
        raise fastapi.HTTPException(status_code=404, detail="Cached image not found")

    return fastapi.Response(
        content=image_bytes,
        media_type="image/webp",
        headers={"Cache-Control": "no-store"}
    )


@app.get("/cache/image/{image_id}/regeneration")
def get_regeneration_status(image_id: str) -> dict:
    if re.fullmatch(r"[0-9a-f]{64}", image_id) is None:
        raise fastapi.HTTPException(status_code=400, detail="Invalid image ID")
    data = naify_cache.get_image_from_cache(image_id)
    if data is None:
        raise fastapi.HTTPException(status_code=404, detail="Cached image not found")
    return {"available": read_regeneration_metadata(data) is not None}


@app.post("/cache/image/{image_id}/regenerate/{mode}")
def regenerate_cached_image(image_id: str, mode: str, request: Request) -> dict:
    # POST only from the local manager; the endpoint may spend NovelAI credits.
    if request.headers.get("origin") != "http://127.0.0.1:8000" or request.headers.get("x-naify-action") != "regenerate-image":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")
    if re.fullmatch(r"[0-9a-f]{64}", image_id) is None:
        raise fastapi.HTTPException(status_code=400, detail="Invalid image ID")
    if mode not in ("original", "current"):
        raise fastapi.HTTPException(status_code=400, detail="Invalid regeneration mode")

    with app.state.request_condition:
        if app.state.shutting_down:
            raise fastapi.HTTPException(status_code=409, detail="Server is shutting down")
        app.state.active_requests += 1
    try:
        image_bytes = naify_cache.get_image_from_cache(image_id)
        if image_bytes is None:
            raise fastapi.HTTPException(status_code=404, detail="Cached image not found")
        saved = read_regeneration_metadata(image_bytes)
        if saved is None:
            raise fastapi.HTTPException(
                status_code=409,
                detail="This cached image has no Naify regeneration metadata"
            )

        with config_lock:
            config = naify_config.model_copy(deep=True)
        if mode == "original":
            # Generation and prompt settings are historical, cache policy is current.
            config.generation = saved["config"].generation
            config.prompt = saved["config"].prompt

        print_log(image_id, f"Regeneration requested ({mode})")
        naify_image_fetcher.fetch_image(
            image_id=image_id,
            secrets=naify_secrets,
            config=config,
            prompt=saved["prompt"],
            worker_thread=app.state.generation_worker,
            char1=saved["char1"],
            char2=saved["char2"],
            char3=saved["char3"],
            force_regeneration=True
        )
        return {"regenerated": True, "image_id": image_id}
    finally:
        with app.state.request_condition:
            app.state.active_requests -= 1
            app.state.request_condition.notify_all()


@app.delete("/cache")
def delete_all_cache(request: Request) -> dict:
    # 다른 사이트에서 사용자의 로컬 캐시를 지우는 요청을 차단한다.
    origin = request.headers.get("origin")
    action = request.headers.get("x-naify-action")
    if origin != "http://127.0.0.1:8000" or action != "clear-cache":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")

    deleted_count = naify_cache.clear_cache()
    return {"deleted_count": deleted_count}


@app.delete("/cache/image/{image_id}")
def delete_cached_image(image_id: str, request: Request) -> dict:
    if request.headers.get("origin") != "http://127.0.0.1:8000" or request.headers.get("x-naify-action") != "delete-image":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")
    if re.fullmatch(r"[0-9a-f]{64}", image_id) is None:
        raise fastapi.HTTPException(status_code=400, detail="Invalid image ID")
    if not naify_cache.delete_image_from_cache(image_id):
        raise fastapi.HTTPException(status_code=404, detail="Cached image not found")
    return {"deleted": True}


@app.post("/queue/cancel_pending")
def cancel_pending_generation_requests(request: Request) -> dict:
    # 웹 관리자에서 발생한 명시적인 요청만 허용한다.
    origin = request.headers.get("origin")
    action = request.headers.get("x-naify-action")
    if origin != "http://127.0.0.1:8000" or action != "cancel-pending":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")

    if app.state.shutting_down:
        raise fastapi.HTTPException(status_code=409, detail="Server is shutting down")

    cancelled_count = naify_image_fetcher.cancel_pending_requests()
    response = {"cancelled_count": cancelled_count}

    return response


@app.get("/get_image")
def get_image(prompt: str, char1: str = "", char2: str = "", char3: str = "") -> fastapi.Response:

    # 1. 종료 상태 검사 및 요청 수 증가
    with app.state.request_condition:

        if app.state.shutting_down:
            raise fastapi.HTTPException(
                status_code=503,
                detail="Server is shutting down"
            )

        app.state.active_requests += 1

    # 2. 등록에 성공한 요청만 try/finally로 관리
    try:
        # 이미지 ID 생성
        image_id: str = naify_image_fetcher.make_image_id(prompt, char1, char2, char3)

        print_log(image_id, "Requested")

        # 이미지 제공
        image_bytes = naify_image_fetcher.fetch_image(
            image_id=image_id,
            secrets=naify_secrets,
            config=naify_config,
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

    finally:
        # 3. 등록된 요청만 카운트 감소
        with app.state.request_condition:

            app.state.active_requests -= 1

            app.state.request_condition.notify_all()



def begin_shutdown(app: fastapi.FastAPI, reason: str) -> bool:
    with app.state.request_condition:
        if app.state.shutting_down:
            return False
        app.state.shutting_down = True

    print_log(content=reason)
    threading.Thread(
        target=shutdown_server,
        args=(app, app.state.uvicorn_server),
        daemon=True
    ).start()
    return True


@app.post("/shutdown")
def request_shutdown(request: Request) -> dict:
    if request.headers.get("origin") != "http://127.0.0.1:8000":
        raise fastapi.HTTPException(status_code=403, detail="Forbidden")

    if not begin_shutdown(request.app, "Shutdown requested; closing log streams"):
        raise fastapi.HTTPException(status_code=409, detail="Shutdown already requested")

    return {"message": "Server shutdown requested"}


# 서버 실행
if __name__ == "__main__":
    import uvicorn

    uvicorn_config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=8000,
        reload=False,
        access_log=False,
        use_colors=False
    )

    uvicorn_server = uvicorn.Server(uvicorn_config)

    app.state.uvicorn_server = uvicorn_server

    # Both listeners share one ASGI lifespan, worker, queue and cache.
    import socket
    from contextlib import ExitStack

    with ExitStack() as stack:
        legacy_socket = uvicorn_config.bind_socket()
        stack.callback(legacy_socket.close)
        sockets = [legacy_socket]
        compact_socket = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                compact_socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            compact_socket.bind(("127.0.0.1", 80))
            sockets.append(compact_socket)
        except OSError as exc:
            print_log(content=f"Port 80 unavailable; using port 8000 only: {exc}")
        uvicorn_server.run(sockets=sockets)

# test urls : 
# http://127.0.0.1:8000/
# http://127.0.0.1:8000/config
# http://127.0.0.1:8000/secrets
# http://127.0.0.1:8000/secrets/status
# http://127.0.0.1:8000/get_image?prompt=1girl
