"""메타데이터를 보존하는 신규 WebP 이미지 압축."""

import struct
from collections.abc import Iterator
from contextlib import contextmanager
from io import BytesIO
from typing import Final

from PIL import Image

from core.naify_regeneration import (
    COMMENT_TAG, MAX_COMMENT_BYTES, RegenerationMetadata, encode_regeneration_metadata
)


WEBP_METHOD: Final[int] = 4


class InvalidWebPError(ValueError):
    """손상되었거나 지원하지 않는 원본 WebP 이미지."""


class ImageOptimizationError(RuntimeError):
    """검증된 원본 이미지의 메타데이터 기록 또는 압축 실패."""


@contextmanager
def open_validated_webp(image_bytes: bytes) -> Iterator[Image.Image]:
    """단일 프레임 WebP의 전체 픽셀 디코딩 검증 및 리소스 정리."""
    try:
        image = Image.open(BytesIO(image_bytes))
    except (OSError, ValueError, SyntaxError, EOFError, RuntimeError, OverflowError, struct.error, Image.DecompressionBombError) as exc:
        raise InvalidWebPError("Invalid WebP image") from exc

    with image:
        try:
            if image.format != "WEBP" or getattr(image, "n_frames", 1) != 1:
                raise InvalidWebPError("Only single-frame WebP images are supported")
            image.load()
        except (OSError, ValueError, SyntaxError, EOFError, RuntimeError, OverflowError, struct.error, Image.DecompressionBombError) as exc:
            raise InvalidWebPError("Invalid WebP image") from exc

        yield image


def optimize_image(
    image_bytes: bytes,
    quality: int = 90,
    metadata: RegenerationMetadata | None = None
) -> bytes:
    """
    EXIF, XMP, ICC 및 재생성 정보를 보존하는 WebP 재압축.

    Args:
        image_bytes: 원본 이미지 바이트.
        quality: 1~100의 WebP 압축 품질.
        metadata: 추가할 Naify 재생성 메타데이터.

    Returns:
        재압축된 WebP 이미지 바이트.

    Raises:
        ValueError: 잘못된 압축 품질.
        InvalidWebPError: 원본 WebP 검증 실패.
        ImageOptimizationError: 정상 이미지의 메타데이터 기록 또는 압축 실패.
    """
    if not 1 <= quality <= 100:
        raise ValueError("WebP quality must be between 1 and 100")

    with open_validated_webp(image_bytes) as image:
        try:
            options = {"format": "WEBP", "quality": quality, "method": WEBP_METHOD}
            for key in ("xmp", "icc_profile"):
                value = image.info.get(key)
                if value:
                    options[key] = value

            if metadata is not None:
                exif = image.getexif()
                encoded_metadata = encode_regeneration_metadata(metadata)
                if len(encoded_metadata) > MAX_COMMENT_BYTES:
                    raise ImageOptimizationError("Regeneration metadata exceeds size limit")
                exif[COMMENT_TAG] = encoded_metadata
                options["exif"] = exif.tobytes()
            elif image.info.get("exif"):
                options["exif"] = image.info["exif"]

            with BytesIO() as output:
                image.save(output, **options)
                optimized_image = output.getvalue()
        except ImageOptimizationError:
            raise
        except (OSError, ValueError, TypeError, SyntaxError, EOFError, OverflowError, RuntimeError, struct.error) as exc:
            raise ImageOptimizationError("WebP optimization failed") from exc

    return optimized_image
