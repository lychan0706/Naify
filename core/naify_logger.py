"""서버 로그 기록 및 SSE 전송을 위한 로그 이력 관리."""

import sys
import threading
from collections import deque
from datetime import datetime

LOG_HISTORY_LIMIT = 300
LOG_WAIT_SECONDS = 1.0

log_history: deque[tuple[int, str]] = deque(maxlen=LOG_HISTORY_LIMIT)
log_condition = threading.Condition()
last_log_id = 0


def print_log(image_id: str = "SERVER", content: str = "") -> None:
    """시간, 요청 ID, 핵심 메시지로 구성된 로그 기록."""
    global last_log_id

    with log_condition:
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        log = f"[{timestamp}] {image_id[:6]} | {content}"
        last_log_id += 1
        log_history.append((last_log_id, log))
        log_condition.notify_all()

    # 콘솔 출력 지연 및 오류에 의한 로그 이력 잠금 유지와 Worker 중단 방지.
    if sys.stdout is not None:
        try:
            print(log)
        except (OSError, ValueError):
            pass


def wait_for_logs(last_seen_id: int, timeout: float = LOG_WAIT_SECONDS) -> list[tuple[int, str]]:
    """새 로그 도착 또는 Heartbeat 주기까지 대기 후 미전송 로그 반환."""
    with log_condition:
        log_condition.wait_for(
            lambda: last_log_id > last_seen_id,
            timeout=timeout
        )
        new_logs = [
            (log_id, log)
            for log_id, log in log_history
            if log_id > last_seen_id
        ]

    return new_logs
