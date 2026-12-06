"""Windows 동결 실행 파일 통합 테스트 전용 릴리스 조회 대체."""

import os
from core import naify_updater

def fixture_update(current: naify_updater.BuildInfo) -> naify_updater.UpdateInfo:
    """로컬 테스트 HTTP 서버의 실제 대상 EXE 정보 반환."""
    update = naify_updater.UpdateInfo(
        naify_updater.BuildInfo("f" * 40, current.number + 1),
        os.environ["NAIFY_TEST_DOWNLOAD_URL"],
        int(os.environ["NAIFY_TEST_DOWNLOAD_SIZE"]),
        os.environ["NAIFY_TEST_DOWNLOAD_HASH"]
    )
    return update

naify_updater.check_for_update = fixture_update
