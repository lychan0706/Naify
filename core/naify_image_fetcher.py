"""이미지 조회, 생성 요청 대기열 및 단일 Worker 관리."""

import asyncio
import threading
import time
from concurrent.futures import Future
from dataclasses import dataclass, field
from hashlib import sha256
from queue import Queue
from typing import Callable, NotRequired, TypedDict

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool

from core import naify_cache
from core.naify_api_work import generate_image_stream
from core.naify_cache import get_image_from_cache
from core.naify_config import NaifyConfig, NaifySecrets
from core.naify_file_io import storage_http_error
from core.naify_image_optimizer import ImageOptimizationError, InvalidWebPError, optimize_image
from core.naify_logger import print_log
from core.naify_regeneration import make_regeneration_metadata


@dataclass
class GenerationRequest:
    """대기열에 등록되는 이미지 생성 요청 및 결과 Future."""

    image_id: str
    secrets: NaifySecrets
    config: NaifyConfig
    prompt: str
    future: Future[bytes] = field(default_factory=Future)
    char1: str = ""
    char2: str = ""
    char3: str = ""
    force_regeneration: bool = False
    test_token: str | None = None


class ActiveGeneration(TypedDict):
    """현재 생성 작업의 표시용 상태."""

    id: str
    started_at: float
    progress: int
    stage: NotRequired[str]
    preview_revision: NotRequired[int]
    test_token: NotRequired[str]


class QueueSnapshot(TypedDict):
    """SSE로 전달하는 대기열 스냅샷."""

    active: ActiveGeneration | None
    waiting: list[str]
    count: int
    cache_revision: int


generation_request_queue: Queue[GenerationRequest | None] = Queue()
queue_state_lock = threading.Lock()
active_generation: ActiveGeneration | None = None
cache_revision = 0
preview_revision = 0
latest_preview: tuple[bytes, str] | None = None

# Worker 종료 시작과 신규 요청 등록의 원자적 처리.
worker_admission_lock = threading.Lock()
worker_exiting = threading.Event()
WORKER_CHECK_INTERVAL = 1.0


def get_queue_snapshot() -> QueueSnapshot:
    """실제 대기열과 활성 생성 작업의 표시용 스냅샷 반환."""
    with queue_state_lock:
        with generation_request_queue.mutex:
            waiting = [
                request.image_id
                for request in generation_request_queue.queue
                if request is not None
            ]

        snapshot: QueueSnapshot = {
            "active": active_generation.copy() if active_generation is not None else None,
            "waiting": waiting,
            "count": len(waiting),
            "cache_revision": cache_revision
        }

    return snapshot


def set_generation_progress(percent: int) -> None:
    """현재 활성 작업의 생성 단계 갱신."""
    with queue_state_lock:
        if active_generation is not None:
            active_generation["progress"] = percent
            active_generation["stage"] = "streaming"


def set_generation_preview(image_bytes: bytes, media_type: str) -> None:
    """현재 작업의 최신 프리뷰 한 장만 메모리에 유지."""
    global latest_preview, preview_revision
    with queue_state_lock:
        if active_generation is not None:
            preview_revision += 1
            latest_preview = (image_bytes, media_type)
            active_generation["preview_revision"] = preview_revision
            active_generation["stage"] = "streaming"


def get_generation_preview(revision: int) -> tuple[bytes, str] | None:
    """요청한 프리뷰 번호와 일치하는 활성 작업 이미지 반환."""
    with queue_state_lock:
        preview = latest_preview if (
            active_generation is not None and active_generation.get("preview_revision") == revision
        ) else None

    return preview


async def fetch_image(
    image_id: str,
    secrets: NaifySecrets,
    config: NaifyConfig,
    prompt: str,
    worker_thread: threading.Thread,
    char1: str = "",
    char2: str = "",
    char3: str = "",
    force_regeneration: bool = False,
    test_token: str | None = None
) -> bytes:
    """
    캐시 이미지 반환 또는 생성 요청 등록 후 결과 대기.

    Args:
        image_id: 캐시 이미지 ID.
        secrets: 요청 시점의 인증 정보.
        config: 요청 시점의 설정 스냅샷.
        prompt: 공통 프롬프트.
        worker_thread: 생성 요청을 처리하는 Worker.
        char1: 첫 번째 캐릭터 프롬프트.
        char2: 두 번째 캐릭터 프롬프트.
        char3: 세 번째 캐릭터 프롬프트.
        force_regeneration: 기존 캐시 우회 여부.
        test_token: 독립 테스트 생성 요청의 화면 식별 토큰.

    Returns:
        캐시 또는 NovelAI 생성 결과의 WebP 바이트.

    Raises:
        HTTPException: Worker 종료 또는 생성 실패에 따른 HTTP 오류.
    """
    image_bytes = None
    if not force_regeneration and test_token is None:
        image_bytes = await run_in_threadpool(get_image_from_cache, image_id)

    if image_bytes is not None:
        await run_in_threadpool(print_log, image_id, "Cache hit")
        return image_bytes

    request = GenerationRequest(
        image_id=image_id,
        secrets=secrets,
        config=config,
        prompt=prompt,
        future=Future(),
        char1=char1,
        char2=char2,
        char3=char3,
        force_regeneration=force_regeneration,
        test_token=test_token
    )
    with worker_admission_lock:
        accepted = not worker_exiting.is_set() and worker_thread.is_alive()
        if accepted:
            generation_request_queue.put(request)

    if not accepted:
        if not worker_thread.is_alive():
            await run_in_threadpool(fail_pending_requests)
        raise HTTPException(status_code=503, detail="Image generation worker stopped")

    await run_in_threadpool(print_log, image_id, "Queued")
    image_bytes = await wait_for_generation(request, worker_thread)

    return image_bytes


def consume_future_exception(future: asyncio.Future[bytes]) -> None:
    """HTTP Task 취소 이후에도 미조회 Future 예외 경고 방지."""
    if not future.cancelled():
        future.exception()


async def wait_for_generation(
    request: GenerationRequest,
    worker_thread: threading.Thread
) -> bytes:
    """HTTP 스레드 점유 및 Worker Future 취소 전파 없는 결과 대기."""
    wrapped_future = asyncio.wrap_future(request.future)
    wrapped_future.add_done_callback(consume_future_exception)

    # asyncio.wait의 시간 제한 및 Task 취소 시 원본 Future 유지.
    while True:
        completed, _ = await asyncio.wait(
            {wrapped_future}, timeout=WORKER_CHECK_INTERVAL
        )
        if completed:
            image_bytes = wrapped_future.result()
            break

        if not worker_thread.is_alive():
            await run_in_threadpool(fail_pending_requests)
            raise HTTPException(status_code=503, detail="Image generation worker stopped")

    return image_bytes


def process_generation_request(
    request: GenerationRequest,
    trim_current_cache: Callable[[], None] | None = None
) -> bytes:
    """
    캐시 재조회, NovelAI 생성, 압축 및 캐시 저장.

    Args:
        request: 대기열에서 가져온 생성 요청.
        trim_current_cache: 최신 캐시 정책 적용 콜백.

    Returns:
        캐시에서 찾거나 새로 생성한 WebP 이미지 바이트.
    """
    global active_generation, cache_revision, latest_preview

    image_id = request.image_id
    config = request.config

    # 대기 중 다른 요청이 생성한 동일 이미지의 중복 생성 방지.
    is_test = request.test_token is not None
    image_bytes = None if request.force_regeneration or is_test else get_image_from_cache(image_id)
    if image_bytes is not None:
        print_log(image_id, "Cache hit | queued")
        return image_bytes

    started_at = time.perf_counter()
    with queue_state_lock:
        latest_preview = None
        active_generation = {
            "id": image_id, "started_at": time.time(), "progress": 0,
            "stage": "requesting", "preview_revision": 0
        }
        if request.test_token is not None:
            active_generation["test_token"] = request.test_token

    print_log(image_id, "Generating | test" if is_test else "Generating")
    try:
        image_bytes = generate_image_stream(
            image_id=image_id,
            naify_secrets=request.secrets,
            naify_config=config,
            prompt=request.prompt,
            char1=request.char1,
            char2=request.char2,
            char3=request.char3,
            on_progress=set_generation_progress,
            on_preview=set_generation_preview
        )
        with queue_state_lock:
            if active_generation is not None:
                active_generation["stage"] = "saving"
                active_generation["progress"] = 100

        original_size = len(image_bytes)
        metadata = make_regeneration_metadata(
            request.prompt, request.char1, request.char2, request.char3, config
        )
        quality = config.cache.test_webp_quality if is_test else config.cache.webp_quality
        try:
            image_bytes = optimize_image(
                image_bytes, quality=quality, metadata=metadata
            )
        except InvalidWebPError as exc:
            raise HTTPException(status_code=502, detail="Invalid NovelAI WebP image") from exc
        except ImageOptimizationError as exc:
            # 정상 원본의 압축 실패 시 일반 생성 결과 보존 및 재생성 캐시 보호.
            if request.force_regeneration or is_test:
                raise HTTPException(status_code=500, detail="Image optimization failed") from exc

            print_log(image_id, "Warning | optimization failed | returning original without cache")
            return image_bytes

        try:
            if is_test:
                naify_cache.save_image_to_cache(image_id, image_bytes, test=True)
            else:
                naify_cache.save_image_to_cache(image_id, image_bytes)
        except OSError as exc:
            if request.force_regeneration or is_test:
                raise storage_http_error(exc) from exc

            # 일반 생성의 캐시 저장 실패와 생성 결과 반환의 분리.
            print_log(image_id, f"Warning | cache save failed | {type(exc).__name__} | uncached")
            return image_bytes

        # 성공한 이미지 교체와 후속 용량 정리의 분리.
        try:
            if is_test:
                naify_cache.trim_cache(config.cache, test=True)
            elif trim_current_cache is None:
                naify_cache.trim_cache(config.cache)
            else:
                trim_current_cache()
        except OSError as exc:
            print_log(image_id, f"Warning | cache trim failed | {type(exc).__name__}")
        finally:
            with queue_state_lock:
                cache_revision += 1

        elapsed = time.perf_counter() - started_at

        print_log(
            image_id,
            f"Generated | {elapsed:.2f}s | "
            f"{original_size / 1024:.0f} -> {len(image_bytes) / 1024:.0f} KiB "
            f"| Q{quality}"
        )
    finally:
        with queue_state_lock:
            active_generation = None
            latest_preview = None

    return image_bytes


def generation_request_queue_processor(
    trim_current_cache: Callable[[], None] | None = None
) -> None:
    """생성 요청 순차 처리 및 종료 시 미완료 요청 정리."""
    try:
        while True:
            request = generation_request_queue.get()
            try:
                if request is None:
                    return

                # 외부에서 취소된 Future의 처리 방지 및 실행 상태 확정.
                if not request.future.set_running_or_notify_cancel():
                    continue

                try:
                    image_bytes = process_generation_request(request, trim_current_cache)
                except Exception as exc:
                    request.future.set_exception(exc)
                    if isinstance(exc, HTTPException):
                        event = "Generation limited" if exc.status_code == 503 else "Failed"
                        print_log(request.image_id, f"{event} | HTTP {exc.status_code} | {type(exc).__name__}")
                    else:
                        print_log(request.image_id, f"Failed | {type(exc).__name__}")
                except BaseException:
                    request.future.set_exception(
                        HTTPException(status_code=503, detail="Image generation worker stopped")
                    )
                    raise
                else:
                    request.future.set_result(image_bytes)
            finally:
                generation_request_queue.task_done()
    finally:
        # Worker 종료 직전의 신규 등록 차단 및 대기 Future 일괄 실패 처리.
        with worker_admission_lock:
            worker_exiting.set()
        fail_pending_requests()


def start_generation_worker(
    trim_current_cache: Callable[[], None] | None = None
) -> threading.Thread:
    """단일 생성 Worker 시작 및 요청 등록 상태 초기화."""
    worker_thread = threading.Thread(
        target=generation_request_queue_processor,
        args=(trim_current_cache,),
        daemon=True
    )
    with worker_admission_lock:
        worker_exiting.clear()
        worker_thread.start()

    return worker_thread


def stop_generation_worker(worker_thread: threading.Thread) -> None:
    """신규 등록 차단 및 대기열 처리를 끝낸 Worker 종료."""
    with worker_admission_lock:
        if worker_thread.is_alive() and not worker_exiting.is_set():
            worker_exiting.set()
            generation_request_queue.put(None)

    if worker_thread.is_alive():
        worker_thread.join()
    fail_pending_requests()


def detach_pending_requests(preserve_stop_signal: bool) -> list[GenerationRequest | None]:
    """호출 시점의 대기 요청만 큐에서 원자적으로 분리."""
    queue = generation_request_queue

    # Queue의 공개 API에 없는 일괄 분리를 위한 내부 잠금 사용.
    with queue.mutex:
        detached_requests = [
            request for request in queue.queue
            if request is not None or not preserve_stop_signal
        ]
        remaining_signals = [
            request for request in queue.queue
            if request is None and preserve_stop_signal
        ]
        queue.queue.clear()
        queue.queue.extend(remaining_signals)
        queue.not_full.notify_all()

    return detached_requests


def resolve_pending_requests(
    detail: str,
    preserve_stop_signal: bool
) -> int:
    """분리한 요청의 실패 결과 전달 및 큐 미완료 작업 수 정리."""
    queue = generation_request_queue
    detached_requests = detach_pending_requests(preserve_stop_signal)
    resolved_count = 0

    # Future 콜백 실행 중 큐 내부 잠금 미보유.
    for request in detached_requests:
        try:
            if request is not None and request.future.set_running_or_notify_cancel():
                request.future.set_exception(HTTPException(status_code=503, detail=detail))
                resolved_count += 1
        finally:
            queue.task_done()

    return resolved_count


def fail_pending_requests() -> None:
    """Worker 종료에 따른 잔여 요청 및 종료 신호 정리."""
    failed_count = resolve_pending_requests(
        "Image generation worker stopped", preserve_stop_signal=False
    )
    if failed_count:
        print_log(content=f"Queue failed | {failed_count} requests")


def cancel_pending_requests() -> int:
    """취소 시점의 대기 요청만 일괄 취소 및 취소 수 반환."""
    cancelled_count = resolve_pending_requests(
        "Image generation request cancelled", preserve_stop_signal=True
    )
    print_log(content=f"Queue cancelled | {cancelled_count} requests")

    return cancelled_count


def make_image_id(prompt: str, char1: str = "", char2: str = "", char3: str = "") -> str:
    """
    공통 및 캐릭터 프롬프트 순서를 보존하는 기존 SHA-256 캐시 ID 생성.

    Args:
        prompt: 공통 프롬프트.
        char1: 첫 번째 캐릭터 프롬프트.
        char2: 두 번째 캐릭터 프롬프트.
        char3: 세 번째 캐릭터 프롬프트.

    Returns:
        기존 캐시와 호환되는 SHA-256 해시 문자열.
    """
    serialized = prompt
    delimiter = "\x1f"
    for char in (char1, char2, char3):
        if char:
            serialized += delimiter + char

    image_id = sha256(serialized.encode("utf-8")).hexdigest()

    return image_id
