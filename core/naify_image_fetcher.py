"""이미지 조회, 생성 요청 대기열 및 단일 Worker 관리."""

import threading
import time
from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from dataclasses import dataclass, field
from hashlib import sha256
from queue import Empty, Queue
from typing import Callable, TypedDict

from fastapi import HTTPException

from core import naify_cache
from core.naify_api_work import generate_image_stream
from core.naify_cache import get_image_from_cache
from core.naify_config import NaifyConfig, NaifySecrets
from core.naify_image_optimizer import optimize_image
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


class ActiveGeneration(TypedDict):
    """현재 생성 작업의 표시용 상태."""

    id: str
    started_at: float
    progress: int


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


def fetch_image(
    image_id: str,
    secrets: NaifySecrets,
    config: NaifyConfig,
    prompt: str,
    worker_thread: threading.Thread,
    char1: str = "",
    char2: str = "",
    char3: str = "",
    force_regeneration: bool = False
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

    Returns:
        캐시 또는 NovelAI 생성 결과의 WebP 바이트.

    Raises:
        HTTPException: Worker 종료 또는 생성 실패에 따른 HTTP 오류.
    """
    image_bytes = None if force_regeneration else get_image_from_cache(image_id)

    if image_bytes is not None:
        print_log(image_id, "Cache hit")
        return image_bytes

    if not worker_thread.is_alive():
        raise HTTPException(status_code=503, detail="Image generation worker stopped")

    request = GenerationRequest(
        image_id=image_id,
        secrets=secrets,
        config=config,
        prompt=prompt,
        future=Future(),
        char1=char1,
        char2=char2,
        char3=char3,
        force_regeneration=force_regeneration
    )
    generation_request_queue.put(request)
    print_log(image_id, "Queued")

    # 정상적인 큐 대기는 유지하되 Worker 비정상 종료에 따른 무한 대기 방지.
    while True:
        try:
            image_bytes = request.future.result(timeout=1.0)
            break
        except FutureTimeoutError:
            if request.future.done():
                raise
            if not worker_thread.is_alive():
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
    global active_generation, cache_revision

    image_id = request.image_id
    config = request.config

    # 대기 중 다른 요청이 생성한 동일 이미지의 중복 생성 방지.
    image_bytes = None if request.force_regeneration else get_image_from_cache(image_id)
    if image_bytes is not None:
        print_log(image_id, "Cache hit | queued")
        return image_bytes

    started_at = time.perf_counter()
    with queue_state_lock:
        active_generation = {"id": image_id, "started_at": time.time(), "progress": 0}

    print_log(image_id, "Generating")
    try:
        image_bytes = generate_image_stream(
            image_id=image_id,
            naify_secrets=request.secrets,
            naify_config=config,
            prompt=request.prompt,
            char1=request.char1,
            char2=request.char2,
            char3=request.char3,
            on_progress=set_generation_progress
        )

        original_size = len(image_bytes)
        metadata = make_regeneration_metadata(
            request.prompt, request.char1, request.char2, request.char3, config
        )
        image_bytes = optimize_image(
            image_bytes, quality=config.cache.webp_quality, metadata=metadata
        )
        naify_cache.save_image_to_cache(image_id, image_bytes)

        # 생성 설정과 압축 품질은 등록 시점, 용량 제한은 저장 시점 정책 적용.
        if trim_current_cache is None:
            naify_cache.trim_cache(config.cache)
        else:
            trim_current_cache()

        elapsed = time.perf_counter() - started_at
        with queue_state_lock:
            cache_revision += 1

        print_log(
            image_id,
            f"Generated | {elapsed:.2f}s | "
            f"{original_size / 1024:.0f} -> {len(image_bytes) / 1024:.0f} KiB "
            f"| Q{config.cache.webp_quality}"
        )
    finally:
        with queue_state_lock:
            active_generation = None

    return image_bytes


def generation_request_queue_processor(
    trim_current_cache: Callable[[], None] | None = None
) -> None:
    """생성 요청 순차 처리 및 Future 결과 또는 예외 전달."""
    while True:
        request = generation_request_queue.get()
        try:
            if request is None:
                return

            try:
                image_bytes = process_generation_request(request, trim_current_cache)
                request.future.set_result(image_bytes)
            except Exception as exc:
                print_log(request.image_id, f"Failed | {type(exc).__name__}")
                request.future.set_exception(exc)
        finally:
            generation_request_queue.task_done()


def stop_generation_worker(worker_thread: threading.Thread) -> None:
    """대기열 처리가 끝난 Worker에 종료 신호 전달 및 정리."""
    if worker_thread.is_alive():
        generation_request_queue.put(None)
        worker_thread.join()


def cancel_pending_requests() -> int:
    """Worker가 아직 가져가지 않은 생성 요청 취소 및 취소 수 반환."""
    cancelled_count = 0

    while True:
        try:
            request = generation_request_queue.get_nowait()
        except Empty:
            break

        try:
            if request is None:
                # 종료 신호는 취소 대상에서 제외.
                generation_request_queue.put(None)
                break

            request.future.set_exception(
                HTTPException(status_code=503, detail="Image generation request cancelled")
            )
            cancelled_count += 1
        finally:
            generation_request_queue.task_done()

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
