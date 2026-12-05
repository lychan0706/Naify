"""메타데이터를 보존하는 신규 WebP 이미지 압축."""
from io import BytesIO
from typing import Final

from PIL import Image

from core.naify_regeneration import (
    COMMENT_TAG, MAX_COMMENT_BYTES, RegenerationMetadata, encode_regeneration_metadata
)


WEBP_METHOD: Final[int] = 4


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
        ValueError: 잘못된 품질 또는 지원하지 않는 애니메이션 이미지.
    """
    if not 1 <= quality <= 100:
        raise ValueError("WebP quality must be between 1 and 100")

    with Image.open(BytesIO(image_bytes)) as image:
        if getattr(image, "n_frames", 1) != 1:
            raise ValueError("Animated WebP is not supported for cache optimization")
        options = {"format": "WEBP", "quality": quality, "method": WEBP_METHOD}
        for key in ("xmp", "icc_profile"):
            value = image.info.get(key)
            if value:
                options[key] = value

        if metadata is not None:
            exif = image.getexif()
            encoded_metadata = encode_regeneration_metadata(metadata)
            if len(encoded_metadata) <= MAX_COMMENT_BYTES:
                exif[COMMENT_TAG] = encoded_metadata
            # 읽기 제한을 초과하는 재생성 메타데이터의 신규 기록 방지.
            options["exif"] = exif.tobytes()
        elif image.info.get("exif"):
            options["exif"] = image.info["exif"]

        with BytesIO() as output:
            image.save(output, **options)
            optimized_image = output.getvalue()

    return optimized_image
