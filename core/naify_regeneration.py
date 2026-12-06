"""WebP EXIF XPComment에 이미지 재생성 입력 및 설정 기록."""

import json
import struct
from io import BytesIO
from typing import Any, TypedDict

from PIL import Image

from core.naify_config import NaifyConfig


class RegenerationMetadata(TypedDict):
    """EXIF에 기록되는 기존 스키마 버전 1의 메타데이터."""

    schema: int
    prompt: str
    char1: str
    char2: str
    char3: str
    generation: dict[str, Any]
    prompt_settings: dict[str, Any]


class RegenerationRequest(TypedDict):
    """검증된 재생성 입력 및 설정."""

    prompt: str
    char1: str
    char2: str
    char3: str
    config: NaifyConfig


COMMENT_TAG = 40092  # NovelAI UserComment 보존을 위한 별도 EXIF 태그.
COMMENT_PREFIX = "Naify:"
MAX_COMMENT_BYTES = 256 * 1024


def make_regeneration_metadata(
    prompt: str, char1: str, char2: str, char3: str, config: NaifyConfig
) -> RegenerationMetadata:
    """API 키 및 서버 경로를 제외한 생성 입력과 설정 기록."""
    metadata: RegenerationMetadata = {
        "schema": 1,
        "prompt": prompt,
        "char1": char1,
        "char2": char2,
        "char3": char3,
        "generation": config.generation.model_dump(mode="json"),
        "prompt_settings": config.prompt.model_dump(mode="json"),
    }

    return metadata


def encode_regeneration_metadata(metadata: RegenerationMetadata) -> bytes:
    """XPComment 형식에 맞춘 UTF-16LE 메타데이터 인코딩."""
    encoded_metadata = (COMMENT_PREFIX + json.dumps(
        metadata, ensure_ascii=False, separators=(",", ":")
    )).encode("utf-16le") + b"\x00\x00"

    return encoded_metadata


def read_regeneration_metadata(image_bytes: bytes) -> RegenerationRequest | None:
    """
    캐시 이미지의 재생성 정보 검증 및 복원.

    Args:
        image_bytes: EXIF를 조회할 WebP 이미지 바이트.

    Returns:
        검증된 재생성 입력 및 설정 또는 정보 부재 시 None.
    """
    metadata: RegenerationRequest | None = None
    try:
        with Image.open(BytesIO(image_bytes)) as image:
            comment = image.getexif().get(COMMENT_TAG)
        if not isinstance(comment, bytes) or len(comment) > MAX_COMMENT_BYTES:
            return metadata
        text = comment.decode("utf-16le").rstrip("\x00")
        if not text.startswith(COMMENT_PREFIX):
            return metadata
        data = json.loads(text[len(COMMENT_PREFIX):])
        if not isinstance(data, dict) or data.get("schema") != 1:
            return metadata
        for key in ("prompt", "char1", "char2", "char3"):
            if not isinstance(data.get(key), str):
                return metadata
        config = NaifyConfig.model_validate({
            "generation": data["generation"],
            "prompt": data["prompt_settings"]
        })
        metadata = {
            "prompt": data["prompt"], "char1": data["char1"],
            "char2": data["char2"], "char3": data["char3"],
            "config": config,
        }
    except (
        KeyError, ValueError, TypeError, OSError, SyntaxError, EOFError,
        Image.DecompressionBombError, RecursionError, OverflowError, struct.error
    ):
        metadata = None

    return metadata
