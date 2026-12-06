"""WebP 캐시의 조회, 원자적 저장, 삭제 및 용량 제한."""

from threading import RLock
from typing import TypedDict

from core.naify_config import CacheConfig
from core.naify_file_io import write_bytes_atomically
from core.naify_logger import print_log
from core.naify_paths import CACHE_DIR, TEST_CACHE_DIR

TEST_CACHE_MAX_SIZE = 100 * 1024 * 1024


class CacheImageInfo(TypedDict):
    """캐시 갤러리에서 사용하는 이미지 정보."""

    id: str
    path: str
    size: int
    modified_at: float


class CacheStatus(TypedDict):
    """전체 캐시 용량 및 이미지 목록."""

    image_count: int
    cache_size: int
    images: list[CacheImageInfo]


# Worker 및 Manager의 동시 캐시 접근 보호.
cache_lock = RLock()


def get_image_from_cache(image_id: str, *, test: bool = False) -> bytes | None:
    """이미지 ID에 해당하는 WebP 데이터 조회."""
    with cache_lock:
        image_path = (TEST_CACHE_DIR if test else CACHE_DIR) / f"{image_id}.webp"
        try:
            image_bytes = image_path.read_bytes()
        except FileNotFoundError:
            image_bytes = None

    return image_bytes


def save_image_to_cache(image_id: str, image_bytes: bytes, *, test: bool = False) -> None:
    """기존 캐시를 보존하는 원자적 이미지 저장."""
    with cache_lock:
        image_path = (TEST_CACHE_DIR if test else CACHE_DIR) / f"{image_id}.webp"
        if test:
            image_path.parent.mkdir(parents=True, exist_ok=True)
        write_bytes_atomically(image_path, image_bytes)


def get_cache_size(*, test: bool = False) -> int:
    """캐시 파일의 총 바이트 수 반환."""
    with cache_lock:
        cache_size = sum(image.stat().st_size for image in (TEST_CACHE_DIR if test else CACHE_DIR).glob("*.webp"))

    return cache_size


def get_cache_status(*, test: bool = False) -> CacheStatus:
    """수정 시각 기준 최신순 캐시 목록 및 용량 반환."""
    with cache_lock:
        images: list[CacheImageInfo] = []
        for image in (TEST_CACHE_DIR if test else CACHE_DIR).glob("*.webp"):
            image_stat = image.stat()
            images.append({
                "id": image.stem,
                "path": str(image.resolve()),
                "size": image_stat.st_size,
                "modified_at": image_stat.st_mtime
            })

        images.sort(key=lambda image: image["modified_at"], reverse=True)
        cache_status: CacheStatus = {
            "image_count": len(images),
            "cache_size": sum(image["size"] for image in images),
            "images": images
        }

    return cache_status


def delete_image_from_cache(image_id: str, *, test: bool = False) -> bool:
    """지정된 캐시 이미지 삭제 및 삭제 성공 여부 반환."""
    with cache_lock:
        image_path = (TEST_CACHE_DIR if test else CACHE_DIR) / f"{image_id}.webp"
        deleted = image_path.is_file()

        if deleted:
            image_path.unlink()
            print_log(image_id, "Test cache deleted" if test else "Cache deleted")

    return deleted


def clear_cache(*, test: bool = False) -> int:
    """전체 캐시 삭제 및 삭제된 이미지 수 반환."""
    with cache_lock:
        deleted_count = 0
        for image in (TEST_CACHE_DIR if test else CACHE_DIR).glob("*.webp"):
            image.unlink()
            deleted_count += 1

        label = "Test cache" if test else "Cache"
        print_log(content=f"{label} cleared | {deleted_count} images")

    return deleted_count


def trim_cache(cache_config: CacheConfig, *, test: bool = False) -> None:
    """용량 제한 초과 시 마지막 수정 시각이 오래된 이미지부터 삭제."""
    with cache_lock:
        cache_images = [(image, image.stat()) for image in (TEST_CACHE_DIR if test else CACHE_DIR).glob("*.webp")]
        cache_images.sort(key=lambda entry: entry[1].st_mtime, reverse=True)
        cache_size = sum(stat.st_size for _, stat in cache_images)
        deleted_count = 0

        max_size = TEST_CACHE_MAX_SIZE if test else cache_config.max_cache_size
        while cache_size > max_size and cache_images:
            image, stat = cache_images.pop()
            image.unlink()
            cache_size -= stat.st_size
            deleted_count += 1

        if deleted_count:
            label = "Test cache" if test else "Cache"
            print_log(content=f"{label} trimmed | {deleted_count} images")
