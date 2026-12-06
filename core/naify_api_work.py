"""NovelAI 인증 및 이미지 생성 API 통신."""

import asyncio
import base64
import binascii
import io
import json
import math
import zipfile
from collections.abc import Callable, Iterable, Iterator
from typing import Any, Final, Literal

import fastapi
import httpx

from core.naify_config import NaifyConfig, NaifySecrets
from core.naify_logger import print_log


NAI_API_URL: Final[str] = "https://image.novelai.net/ai/generate-image"
NAI_STREAM_URL: Final[str] = "https://image.novelai.net/ai/generate-image-stream"
NAI_SUBSCRIPTION_URL: Final[str] = "https://image.novelai.net/user/subscription"
MAX_PREVIEW_BYTES: Final[int] = 4 * 1024 * 1024
MAX_FINAL_BYTES: Final[int] = 32 * 1024 * 1024
MAX_EVENT_CHARS: Final[int] = (MAX_FINAL_BYTES + 2) // 3 * 4 + 65536
GENERATION_TIMEOUT: Final[float] = 60.0
ApiKeyStatus = Literal["valid", "invalid", "unavailable", "missing"]


def validate_api_key(api_key: str) -> ApiKeyStatus:
    """API 키 유효성 및 인증 서버 연결 상태 확인."""
    if not api_key.strip():
        status: ApiKeyStatus = "missing"
        return status

    # HTTP 헤더에 사용할 수 없는 인증 정보의 사전 차단.
    if not api_key.isascii() or any(not 33 <= ord(char) <= 126 for char in api_key):
        status = "invalid"
        return status

    try:
        response = httpx.get(
            NAI_SUBSCRIPTION_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=10.0
        )
    except httpx.RequestError:
        status = "unavailable"
    else:
        if response.status_code == 200:
            status = "valid"
        elif response.status_code in (401, 403):
            status = "invalid"
        else:
            status = "unavailable"

    return status


def build_payload(
    config: NaifyConfig, prompt: str, char1: str, char2: str, char3: str
) -> dict[str, Any]:
    """
    공통 및 캐릭터별 프롬프트의 NovelAI 요청 Payload 구성.

    Args:
        config: 생성 및 프롬프트 설정.
        prompt: 공통 프롬프트.
        char1: 첫 번째 캐릭터 프롬프트.
        char2: 두 번째 캐릭터 프롬프트.
        char3: 세 번째 캐릭터 프롬프트.

    Returns:
        NovelAI 생성 요청의 JSON Payload.
    """
    base_prompt = config.prompt.base_prompt.strip()
    prompt = prompt.strip()
    base_caption = ", ".join(value for value in (base_prompt, prompt) if value)

    char_captions = [
        {"char_caption": character, "centers": [{"x": 0.5, "y": 0.5}]}
        for character in (char1, char2, char3)
        if character.strip()
    ]
    negative_char_captions = [
        {"char_caption": "", "centers": [{"x": 0.5, "y": 0.5}]}
        for _ in char_captions
    ]

    payload = {
        "action": "generate",
        "input": base_caption,
        "model": config.generation.model,
        "parameters": {
            "width": config.generation.width,
            "height": config.generation.height,
            "n_samples": 1,
            "negative_prompt": config.prompt.negative_prompt,
            "steps": config.generation.steps,
            "scale": config.generation.prompt_guidance,
            "sampler": config.generation.sampler,
            "noise_schedule": config.generation.noise_schedule,
            "cfg_rescale": config.generation.prompt_guidance_rescale,
            "params_version": 3,
            "image_format": "webp",
            "v4_prompt": {
                "caption": {
                    "base_caption": base_caption,
                    "char_captions": char_captions
                },
                "use_coords": False,
                "use_order": True
            },
            "v4_negative_prompt": {
                "caption": {
                    "base_caption": config.prompt.negative_prompt,
                    "char_captions": negative_char_captions
                },
                "legacy_uc": False,
                "use_coords": False,
                "use_order": True
            }
        }
    }

    return payload


def extract_image_from_zip(zip_data: bytes) -> bytes:
    """비스트리밍 API 응답 ZIP에서 첫 번째 WebP 이미지 추출."""
    with zipfile.ZipFile(io.BytesIO(zip_data), "r") as response_zip:
        image_files = [
            entry for entry in response_zip.infolist()
            if not entry.is_dir() and entry.filename.lower().endswith(".webp")
        ]
        if not image_files:
            raise ValueError("No WebP image found in NovelAI response")

        image_bytes = response_zip.read(image_files[0])
        if not is_webp(image_bytes):
            raise ValueError("Invalid WebP image data")

    return image_bytes


def is_webp(image_bytes: bytes) -> bool:
    """RIFF 및 WEBP 헤더의 기본 형식 확인."""
    valid = (
        len(image_bytes) >= 12
        and image_bytes[:4] == b"RIFF"
        and image_bytes[8:12] == b"WEBP"
    )

    return valid


def verify_generation_response(image_id: str, response: httpx.Response) -> None:
    """NovelAI 오류 응답의 공통 HTTP 예외 변환."""
    if response.status_code in (200, 201):
        return

    if response.status_code in (401, 403):
        status_code, detail = 502, "NovelAI authentication failed"
    elif response.status_code == 429:
        status_code, detail = 503, "NovelAI generation is temporarily limited"
    else:
        status_code, detail = 502, "NovelAI Image Generation Failed"

    # 외부 오류 응답에 포함될 수 있는 프롬프트 및 인증 정보의 로그 노출 방지.
    print_log(image_id, f"NovelAI HTTP {response.status_code} | {detail}")
    raise fastapi.HTTPException(status_code=status_code, detail=detail)


def generate_image(
    image_id: str, naify_secrets: NaifySecrets, naify_config: NaifyConfig,
    prompt: str, char1: str = "", char2: str = "", char3: str = ""
) -> bytes:
    """비스트리밍 NovelAI 이미지 생성 호환 경로."""
    try:
        generation_response = httpx.post(
            timeout=120.0,
            url=NAI_API_URL,
            headers={"Authorization": f"Bearer {naify_secrets.nai_api_key}"},
            json=build_payload(naify_config, prompt, char1, char2, char3)
        )
    except httpx.TimeoutException as exc:
        print_log(image_id, f"NovelAI timeout | {type(exc).__name__}")
        raise fastapi.HTTPException(status_code=504, detail="NovelAI request timed out") from exc
    except httpx.RequestError as exc:
        print_log(image_id, f"NovelAI connection failed | {type(exc).__name__}")
        raise fastapi.HTTPException(status_code=502, detail="Could not connect to NovelAI") from exc

    verify_generation_response(image_id, generation_response)

    try:
        image_bytes = extract_image_from_zip(zip_data=generation_response.content)
    except (zipfile.BadZipFile, ValueError, RuntimeError, EOFError, OSError) as exc:
        print_log(image_id, f"Invalid NovelAI archive | {type(exc).__name__}")
        raise fastapi.HTTPException(status_code=502, detail="Invalid NovelAI image response") from exc

    return image_bytes


def iter_generation_events(lines: Iterable[str]) -> Iterator[tuple[str, dict[str, Any]]]:
    """NovelAI SSE 스트림의 이벤트 이름 및 JSON 데이터 파싱."""
    event_name = ""
    data_lines: list[str] = []
    data_chars = 0

    def parse_event() -> tuple[str, dict[str, Any]] | None:
        """누적된 SSE 데이터의 단일 이벤트 변환."""
        parsed_event = None
        if not data_lines:
            return parsed_event
        data = "\n".join(data_lines)
        if data == "[DONE]":
            return parsed_event
        try:
            payload = json.loads(data)
        except (ValueError, RecursionError) as exc:
            raise fastapi.HTTPException(status_code=502, detail="Invalid NovelAI stream event") from exc
        if not isinstance(payload, dict):
            raise fastapi.HTTPException(status_code=502, detail="Invalid NovelAI stream event")
        parsed_event = (event_name or str(payload.get("event_type", "")), payload)

        return parsed_event

    for line in lines:
        if not line.strip():
            if "\n".join(data_lines) == "[DONE]":
                return
            parsed = parse_event()
            if parsed is not None:
                yield parsed
            event_name, data_lines, data_chars = "", [], 0
        elif line.startswith("event:"):
            event_name = line[6:].strip()
        elif line.startswith("data:"):
            data = line[5:].lstrip(" ")
            data_chars += len(data)
            if data_chars > MAX_EVENT_CHARS:
                raise fastapi.HTTPException(status_code=502, detail="NovelAI stream event exceeds size limit")
            data_lines.append(data)

    parsed = parse_event()
    if parsed is not None:
        yield parsed


def decode_generation_preview(encoded: Any) -> tuple[bytes, str] | None:
    """크기 제한 및 지원 이미지 형식의 중간 프리뷰 추출."""
    preview = None
    if not isinstance(encoded, str) or len(encoded) > (MAX_PREVIEW_BYTES + 2) // 3 * 4:
        return preview
    try:
        data = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return preview

    if len(data) > MAX_PREVIEW_BYTES:
        return preview
    if data.startswith(b"\xff\xd8\xff"):
        preview = (data, "image/jpeg")
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        preview = (data, "image/png")
    elif is_webp(data):
        preview = (data, "image/webp")

    return preview


async def iter_async_generation_events(lines):
    """비동기 SSE 수신 및 이벤트 크기 제한."""
    block = []
    size = 0
    async for line in lines:
        if not line.strip():
            if any(item.startswith("data:") and item[5:].strip() == "[DONE]" for item in block):
                return
            for event in iter_generation_events(block):
                yield event
            block = []
            size = 0
        else:
            size += len(line)
            if size > MAX_EVENT_CHARS:
                raise fastapi.HTTPException(status_code=502, detail="NovelAI stream event exceeds size limit")
            block.append(line)
    for event in iter_generation_events(block):
        yield event


def generate_image_stream(
    image_id: str, naify_secrets: NaifySecrets, naify_config: NaifyConfig,
    prompt: str, char1: str = "", char2: str = "", char3: str = "",
    on_progress: Callable[[int], None] | None = None,
    on_preview: Callable[[bytes, str], None] | None = None
) -> bytes:
    """Worker에서 60초 전체 제한의 비동기 생성 스트림 실행."""
    try:
        image_bytes = asyncio.run(_generate_image_stream(
            image_id, naify_secrets, naify_config, prompt, char1, char2, char3,
            on_progress, on_preview
        ))
    except TimeoutError as exc:
        print_log(image_id, "NovelAI generation deadline exceeded")
        raise fastapi.HTTPException(status_code=504, detail="NovelAI generation timed out") from exc
    return image_bytes


async def _generate_image_stream(
    image_id: str, naify_secrets: NaifySecrets, naify_config: NaifyConfig,
    prompt: str, char1: str = "", char2: str = "", char3: str = "",
    on_progress: Callable[[int], None] | None = None,
    on_preview: Callable[[bytes, str], None] | None = None
) -> bytes:
    """
    NovelAI SSE 생성 진행 단계 및 최종 WebP 수신.

    Args:
        image_id: 로그 식별용 캐시 이미지 ID.
        naify_secrets: NovelAI 인증 정보.
        naify_config: 이미지 생성 설정.
        prompt: 공통 프롬프트.
        char1: 첫 번째 캐릭터 프롬프트.
        char2: 두 번째 캐릭터 프롬프트.
        char3: 세 번째 캐릭터 프롬프트.
        on_progress: 실제 생성 단계의 진행률 콜백.
        on_preview: 최신 중간 이미지와 MIME 유형 전달 콜백.

    Returns:
        최종 WebP 이미지 바이트.

    Raises:
        fastapi.HTTPException: API 오류, 연결 실패 또는 응답 형식 오류.
    """
    payload = build_payload(naify_config, prompt, char1, char2, char3)
    payload["parameters"]["stream"] = "sse"

    final_image = None
    last_progress = -1

    try:
        async with asyncio.timeout(GENERATION_TIMEOUT), httpx.AsyncClient() as client, client.stream(
            "POST", NAI_STREAM_URL,
            headers={"Authorization": f"Bearer {naify_secrets.nai_api_key}"},
            json=payload, timeout=GENERATION_TIMEOUT
        ) as response:
            verify_generation_response(image_id, response)

            async for event_type, event in iter_async_generation_events(response.aiter_lines()):
                if event_type == "error":
                    print_log(image_id, "NovelAI stream error")
                    raise fastapi.HTTPException(status_code=502, detail="NovelAI image stream failed")

                if event_type == "intermediate":
                    if on_preview is not None:
                        preview = decode_generation_preview(event.get("image"))
                        if preview is not None:
                            on_preview(*preview)
                    step = event.get("step_ix")
                    steps = event.get("steps") or naify_config.generation.steps
                    if (
                        type(step) is int and 0 <= step <= 1_000_000
                        and type(steps) in (int, float) and 1 <= steps <= 1_000_000
                        and math.isfinite(steps)
                    ):
                        percent = max(0, min(99, round((step + 1) / steps * 100)))
                        if percent > last_progress:
                            last_progress = percent
                            if on_progress is not None:
                                on_progress(percent)

                elif event_type == "final":
                    encoded = event.get("image")
                    if not isinstance(encoded, str) or len(encoded) > (MAX_FINAL_BYTES + 2) // 3 * 4:
                        raise fastapi.HTTPException(status_code=502, detail="NovelAI final image missing or too large")
                    try:
                        final_image = base64.b64decode(encoded, validate=True)
                    except (binascii.Error, ValueError) as exc:
                        raise fastapi.HTTPException(status_code=502, detail="Invalid NovelAI final image") from exc

                    if len(final_image) > MAX_FINAL_BYTES or not is_webp(final_image):
                        raise fastapi.HTTPException(status_code=502, detail="Invalid NovelAI image response")

                    # 최종 이미지 수신 이후 불필요한 스트림 대기 방지.
                    break

    except httpx.TimeoutException as exc:
        print_log(image_id, f"NovelAI timeout | {type(exc).__name__}")
        raise fastapi.HTTPException(status_code=504, detail="NovelAI request timed out") from exc
    except httpx.RequestError as exc:
        print_log(image_id, f"NovelAI connection failed | {type(exc).__name__}")
        raise fastapi.HTTPException(status_code=502, detail="Could not connect to NovelAI") from exc

    if final_image is None or not is_webp(final_image):
        print_log(image_id, "Invalid NovelAI final WebP image")
        raise fastapi.HTTPException(status_code=502, detail="Invalid NovelAI image response")

    return final_image
