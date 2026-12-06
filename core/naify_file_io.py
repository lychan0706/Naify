"""설정 및 캐시 파일의 원자적 저장."""

import errno
import os
import tempfile
from pathlib import Path

from fastapi import HTTPException

from core.naify_logger import print_log


def storage_http_error(error: OSError) -> HTTPException:
    """파일 시스템 오류의 안전한 HTTP 상태 및 메시지 변환."""
    if error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)):
        status_code, detail = 507, "Insufficient storage space"
    elif isinstance(error, PermissionError):
        status_code, detail = 500, "Storage access denied"
    else:
        status_code, detail = 500, "Storage operation failed"

    http_error = HTTPException(status_code=status_code, detail=detail)

    return http_error


def write_bytes_atomically(path: Path, content: bytes) -> None:
    """동일 디렉터리의 임시 파일을 이용한 원자적 파일 교체."""
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(content)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())

        # 기록이 완료되기 전까지 기존 파일 보존.
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError as exc:
                # 임시 파일 정리 실패에 따른 최초 저장 예외 은폐 방지.
                print_log(content=f"Warning | temporary file cleanup failed | {type(exc).__name__}")
