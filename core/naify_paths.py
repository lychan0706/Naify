"""운영체제 및 패키징 환경에 따른 데이터와 리소스 경로 관리."""

import os
import sys
from pathlib import Path
from typing import Final


def get_data_dir() -> Path:
    """운영체제별 사용자 데이터 디렉터리 반환."""
    if os.name == "nt":
        data_dir = Path(os.environ["LOCALAPPDATA"]) / "Naify"
    else:
        data_dir = Path.home() / ".local" / "share" / "naify"

    return data_dir


def get_resource_dir() -> Path:
    """일반 Python 및 PyInstaller 실행 환경의 리소스 경로 반환."""
    if getattr(sys, "frozen", False):
        resource_dir = Path(getattr(sys, "_MEIPASS"))
    else:
        resource_dir = Path(__file__).resolve().parent.parent

    return resource_dir


def ensure_data_dirs() -> None:
    """사용자 데이터 및 캐시 디렉터리 생성."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)


DATA_DIR: Final[Path] = get_data_dir()
CONFIG_PATH: Final[Path] = DATA_DIR / "config.json"
SECRETS_PATH: Final[Path] = DATA_DIR / "secrets.json"
CACHE_DIR: Final[Path] = DATA_DIR / "cache"
TEST_CACHE_DIR: Final[Path] = DATA_DIR / "test_cache"
RESOURCE_DIR: Final[Path] = get_resource_dir()
WEB_DIR: Final[Path] = RESOURCE_DIR / "web"
