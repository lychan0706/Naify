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


# 기존 호출부의 이벤트 이름은 유지하고 표시 문구와 분류를 함께 결정한다.
# 값은 한국어 문구, 로그 분류, 사용자에게 보여 줄 해결 방법 순서다.
LOG_MESSAGES = {
    "API key | missing": ("NovelAI API 키 미등록", "server", ""),
    "API key | valid": ("NovelAI API 키 인증 완료", "success", ""),
    "API key | invalid": ("NovelAI API 키가 유효하지 않음", "error", "새 API 키를 발급받아 등록하세요."),
    "API key | unavailable": ("NovelAI API 키 인증 서버에 연결할 수 없음", "warning", ""),
    "API key rejected": ("NovelAI API 키 인증 실패", "error", "키를 다시 확인하거나 새로 발급받으세요."),
    "API key validation unavailable": ("NovelAI 인증 서버에 연결할 수 없음", "error", "인터넷 연결을 확인한 후 다시 등록하세요."),
    "API key saved": ("NovelAI API 키 저장 완료", "success", ""),
    "Config saved": ("설정 저장 완료", "success", ""),
    "Startup failed": ("Naify 시작 실패", "error", "해당 설정 파일과 접근 권한을 확인하세요."),
    "Storage error": ("저장소 오류", "error", "디스크 여유 공간과 Naify 데이터 폴더의 쓰기 권한을 확인하세요."),
    "Cache hit | queued": ("대기 중인 요청에 저장된 이미지 사용", "success", ""),
    "Cache hit": ("저장된 이미지 사용", "success", ""),
    "Queued": ("이미지 생성 대기열에 추가됨", "generation", ""),
    "Generating | test": ("테스트 이미지 생성 중", "generation", ""),
    "Generating": ("이미지 생성 중", "generation", ""),
    "Regenerate | original": ("원본 설정으로 이미지 재생성", "generation", ""),
    "Regenerate | current": ("현재 설정으로 이미지 재생성", "generation", ""),
    "Generated": ("이미지 생성 완료", "success", ""),
    "Test cache deleted": ("테스트 캐시 이미지 삭제 완료", "server", ""),
    "Cache deleted": ("이미지 캐시에서 삭제 완료", "server", ""),
    "Test cache cleared": ("테스트 캐시 비우기 완료", "server", ""),
    "Cache cleared": ("이미지 캐시 비우기 완료", "server", ""),
    "Test cache trimmed": ("테스트 캐시 용량 정리 완료", "server", ""),
    "Cache trimmed": ("이미지 캐시 용량 정리 완료", "server", ""),
    "Queue failed": ("대기 중인 요청 처리 실패", "error", "Naify를 다시 실행하고 요청을 다시 보내세요."),
    "Queue cancelled": ("대기 중인 요청 취소 완료", "server", ""),
    "NovelAI HTTP 401 | NovelAI authentication failed": ("NovelAI HTTP 401 | 인증 실패", "error", "API 키와 구독의 이미지 생성 이용 권한을 확인하세요."),
    "NovelAI HTTP 403 | NovelAI authentication failed": ("NovelAI HTTP 403 | 인증 실패", "error", "API 키와 구독의 이미지 생성 이용 권한을 확인하세요."),
    "NovelAI HTTP 429 | NovelAI generation is temporarily limited": ("NovelAI HTTP 429 | 일시적으로 이미지 생성이 제한됨", "warning", "잠시 후 다시 시도하세요."),
    "NovelAI timeout": ("NovelAI 응답 시간 초과", "error", "잠시 후 다시 시도하고, 계속 실패하면 연결 상태를 확인하세요."),
    "NovelAI connection failed": ("NovelAI 연결 실패", "error", "인터넷 연결과 NovelAI 서비스 상태를 확인하세요."),
    "NovelAI generation deadline exceeded": ("NovelAI 이미지 생성 제한 시간 초과", "error", "잠시 후 다시 시도하세요."),
    "Invalid NovelAI archive": ("NovelAI 이미지 압축 파일을 읽을 수 없음", "error", "잠시 후 다시 시도하세요."),
    "NovelAI stream error": ("NovelAI 이미지 스트림 오류", "error", "잠시 후 다시 시도하세요."),
    "Invalid NovelAI final WebP image": ("NovelAI의 최종 WebP 이미지가 손상됨", "error", "잠시 후 다시 시도하세요."),
    "Generation limited": ("이미지 생성이 일시적으로 제한됨", "warning", ""),
    "Failed": ("이미지 생성 실패", "error", "같은 이미지 ID의 앞선 로그를 확인하세요."),
    "Port 80 recovered": ("이미지 포트 80번 복구 완료", "success", ""),
    "Port 80 unavailable | using 8000": ("80번 포트 사용 불가 | 8000번 포트로 대체", "warning", ""),
    "Warning | optimization failed | returning original without cache": ("이미지 압축 실패 | 원본 반환, 캐시 저장 생략", "warning", ""),
    "Warning | cache save failed": ("캐시 저장 실패", "warning", ""),
    "Warning | cache trim failed": ("캐시 용량 정리 실패", "warning", ""),
    "Warning | temporary file cleanup failed": ("임시 파일 삭제 실패", "warning", ""),
    "Warning | update log unavailable": ("업데이트 진단 파일 기록 실패", "warning", ""),
    "Warning | update temporary file cleanup failed": ("업데이트 임시 파일 삭제 실패", "warning", ""),
    "Update | Warning | helper termination not confirmed": ("업데이트 도우미 종료를 확인하지 못함", "warning", ""),
    "Update | Warning | temporary file cleanup failed": ("업데이트 임시 파일 삭제 실패", "warning", ""),
    "Update | Update requested": ("업데이트 요청", "server", ""),
    "Update | downloading": ("업데이트 다운로드 중", "server", ""),
    "Update | Downloading": ("업데이트 다운로드 중", "server", ""),
    "Update | Download complete": ("업데이트 다운로드 완료", "success", ""),
    "Update | Size, SHA-256 and PE header verified": ("업데이트 크기, SHA-256 및 PE 헤더 확인 완료", "success", ""),
    "Update | Download interrupted": ("업데이트 다운로드 중단", "error", "연결 상태를 확인한 후 업데이트를 다시 시도하세요."),
    "Update | Starting PowerShell helper": ("PowerShell 업데이트 도우미 시작 중", "server", ""),
    "Update | Helper spawned": ("업데이트 도우미 시작 완료", "server", ""),
    "Update | Helper exited before readiness": ("업데이트 준비 중 도우미 종료", "error", "Naify를 다시 실행한 후 업데이트를 다시 시도하세요."),
    "Update | Helper ready; graceful shutdown permitted": ("업데이트 준비 완료", "success", ""),
    "Update | Helper readiness timeout": ("업데이트 도우미 응답 시간 초과", "error", "잠시 후 업데이트를 다시 시도하세요."),
    "Update | Helper launch failed": ("업데이트 도우미 실행 실패", "error", "PowerShell 실행과 설치 폴더 권한을 확인하세요."),
    "Update | Graceful shutdown requested": ("업데이트를 적용하기 위해 Naify 종료 요청", "server", ""),
    "Update | Update failed": ("업데이트 실패", "error", "연결 상태와 설치 폴더 권한을 확인하세요."),
    "Update | Server stopped; exiting application process": ("서버 종료 완료 | 앱 프로세스 종료 중", "server", ""),
    "Shutdown | worker stopped with pending tasks": ("서버 종료 | 처리하지 못한 요청이 남아 있음", "error", "Naify를 다시 실행한 뒤 요청을 다시 보내세요."),
    "Shutdown | all requests completed": ("서버 종료 | 모든 요청 처리 완료", "server", ""),
    "Shutdown | Manager disconnected": ("서버 종료 | Manager 연결 종료", "server", ""),
    "Shutdown | update ready": ("서버 종료 | 업데이트 준비 완료", "server", ""),
    "Shutdown | requested": ("서버 종료 | 종료 요청 수신", "server", ""),
    "Shutdown | Ctrl+C": ("서버 종료 | Ctrl+C", "server", ""),
    "Shutdown | SIGTERM": ("서버 종료 | SIGTERM", "server", ""),
}


class LogLine(str):
    """문자열 로그와 함께 Manager에 전달할 표시 정보."""

    def __new__(cls, message: str, category: str, help_text: str = ""):
        line = super().__new__(cls, message)
        line.category = category
        line.important = category == "error"
        line.help_text = help_text
        return line


def format_log(timestamp: str, image_id: str, content: str) -> LogLine:
    """정해진 이벤트 문구를 번역하고 ID 및 기술 세부 정보 유지."""
    category = "server"
    help_text = ""
    label, separator, details = content.partition(" | ")
    # 여러 세부 필드를 포함하는 이벤트 이름도 뒤에서부터 좁혀 가며 조회.
    parts = content.split(" | ")
    for count in range(len(parts), 0, -1):
        prefix = " | ".join(parts[:count])
        if prefix in LOG_MESSAGES:
            label, category, help_text = LOG_MESSAGES[prefix]
            details = " | ".join(parts[count:])
            separator = " | " if details else ""
            break
    else:
        if label.startswith("NovelAI HTTP "):
            separator = " | "
            details = "이미지 생성 요청 실패"
            category = "error"
            help_text = "NovelAI 서비스 상태와 이미지 생성 설정을 확인하세요."
        elif content.startswith(("Update | downloading ", "Update | Downloading ")):
            _, _, update_details = content.split(" ", 2)
            label = "업데이트 다운로드 중"
            separator = " | "
            details = update_details.split(" ", 1)[1]
        else:
            label, separator, details = content, "", ""

    details = details.removesuffix(" | uncached")
    if details.endswith(" images"):
        details = details.removesuffix(" images") + "장"
    if details.endswith(" requests"):
        details = details.removesuffix(" requests") + "건"
    message = f"[{timestamp}] {image_id[:6]} | {label}{separator}{details}"
    return LogLine(message, category, help_text)


def log_event(line: str) -> dict[str, str | bool]:
    """Manager의 색상, 필터, 중요 알림을 문구와 독립적으로 전달."""
    return {
        "message": line,
        "category": getattr(line, "category", "server"),
        "important": getattr(line, "important", False),
        "help": getattr(line, "help_text", ""),
    }


def print_log(image_id: str = "SERVER", content: str = "") -> None:
    """시간, 요청 ID, 핵심 메시지로 구성된 로그 기록."""
    global last_log_id

    with log_condition:
        timestamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        log = format_log(timestamp, image_id, content)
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
