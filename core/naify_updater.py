"""Windows 배포 빌드 확인, 검증 및 안전 종료 이후 실행 파일 교체."""

import base64
import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import httpx

from core.naify_logger import print_log
from core.naify_paths import DATA_DIR, RESOURCE_DIR

REPOSITORY: Final[str] = "lychan0706/Naify"
RELEASES_URL: Final[str] = f"https://api.github.com/repos/{REPOSITORY}/releases"
MAX_EXE_BYTES: Final[int] = 150 * 1024 * 1024
UPDATE_METADATA_PATTERN = re.compile(
    r"^Naify-Update: ([1-9][0-9]{0,9}) ([0-9a-f]{40}) ([1-9][0-9]{0,8}) ([0-9a-f]{64})$",
    re.MULTILINE
)
update_lock = threading.Lock()
update_progress_lock = threading.Lock()
update_progress: dict[str, str | int] = {"stage": "idle", "received": 0, "total": 0}


def set_update_progress(stage: str, received: int = 0, total: int = 0) -> None:
    """다운로드 단계와 실제 수신 바이트의 동기화."""
    with update_progress_lock:
        update_progress.update(stage=stage, received=received, total=total)


def get_update_progress() -> dict[str, str | int]:
    """현재 업데이트 진행 상태의 독립적인 스냅샷 반환."""
    with update_progress_lock:
        snapshot = update_progress.copy()

    return snapshot


@dataclass(frozen=True)
class BuildInfo:
    """배포 커밋 및 워크플로 빌드 번호."""
    commit: str
    number: int


@dataclass(frozen=True)
class UpdateInfo:
    """검증된 릴리스 메타데이터와 실행 파일 다운로드 정보."""
    build: BuildInfo
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class UpdatePlan:
    """동일 디렉터리에 저장한 업데이트 파일과 교체 대상."""
    target: Path
    staged: Path
    sha256: str


pending_update: UpdatePlan | None = None


def get_current_build() -> BuildInfo | None:
    """공식 Windows 개발 빌드에서만 업데이트 채널 활성화."""
    build = None
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return build

    try:
        data = json.loads((RESOURCE_DIR / "build-info.json").read_text(encoding="utf-8-sig"))
        commit = data["commit"]
        number = data["number"]
        if (
            data["channel"] == "development"
            and isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit)
            and type(number) is int and number > 0
        ):
            build = BuildInfo(commit, number)
    except (OSError, ValueError, KeyError, TypeError):
        pass

    return build


def select_update(releases: Any, current: BuildInfo) -> UpdateInfo | None:
    """게시된 개발 릴리스 중 현재보다 높은 빌드 번호 선택."""
    if not isinstance(releases, list):
        raise ValueError("Invalid release response")

    selected = None
    for release in releases:
        if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not True:
            continue
        body = release.get("body")
        if not isinstance(body, str):
            continue
        match = UPDATE_METADATA_PATTERN.search(body)
        if match is None:
            continue

        number, commit, size, sha256 = match.groups()
        build = BuildInfo(commit, int(number))
        expected_size = int(size)
        tag = f"dev-{commit[:7]}"
        if (
            build.number <= current.number or build.commit == current.commit
            or release.get("tag_name") != tag or release.get("target_commitish") != commit
            or not 0 < expected_size <= MAX_EXE_BYTES
        ):
            continue

        url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/Naify.exe"
        assets = release.get("assets")
        if not isinstance(assets, list):
            continue
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            if (
                asset.get("name") == "Naify.exe" and asset.get("state") == "uploaded"
                and asset.get("size") == expected_size
                and asset.get("browser_download_url") == url
                and asset.get("digest") in (None, f"sha256:{sha256}")
            ):
                if selected is None or build.number > selected.build.number:
                    selected = UpdateInfo(build, url, expected_size, sha256)
                break

    return selected


def check_for_update(current: BuildInfo) -> UpdateInfo | None:
    """고정 저장소의 공개 개발 릴리스 조회."""
    response = httpx.get(
        RELEASES_URL,
        params={"per_page": 30},
        headers={"Accept": "application/vnd.github+json", "User-Agent": "Naify-Updater"},
        timeout=10.0
    )
    response.raise_for_status()
    update = select_update(response.json(), current)

    return update


def download_update(update: UpdateInfo, target: Path) -> UpdatePlan:
    """동일 디렉터리 다운로드 및 크기·SHA-256·PE 헤더 검증."""
    descriptor, name = tempfile.mkstemp(prefix=".naify-", suffix=".update", dir=target.parent)
    staged = Path(name)
    digest = hashlib.sha256()
    count = 0
    deadline = time.monotonic() + 180
    plan = None
    set_update_progress("downloading", 0, update.size)
    try:
        with os.fdopen(descriptor, "wb") as output:
            with httpx.stream(
                "GET", update.url, follow_redirects=True,
                timeout=httpx.Timeout(30.0, connect=10.0)
            ) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    count += len(chunk)
                    if count > update.size or time.monotonic() > deadline:
                        raise ValueError("Update size or time limit exceeded")
                    digest.update(chunk)
                    output.write(chunk)
                    set_update_progress("downloading", count, update.size)
            output.flush()
            os.fsync(output.fileno())

        set_update_progress("verifying", count, update.size)
        if count != update.size or digest.hexdigest() != update.sha256:
            raise ValueError("Update integrity check failed")
        with staged.open("rb") as file:
            header = file.read(64)
            if len(header) != 64 or header[:2] != b"MZ":
                raise ValueError("Invalid Windows executable")
            pe_offset = int.from_bytes(header[60:64], "little")
            if not 64 <= pe_offset <= count - 4:
                raise ValueError("Invalid PE header")
            file.seek(pe_offset)
            if file.read(4) != b"PE\x00\x00":
                raise ValueError("Invalid PE header")

        plan = UpdatePlan(target, staged, update.sha256)
    finally:
        if plan is None:
            set_update_progress("failed")
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                print_log(content="Warning | update temporary file cleanup failed")

    return plan


# 환경 변수 기반 경로 전달 및 PowerShell 명령 문자열 삽입 방지.
REPLACE_SCRIPT: Final[str] = r"""
$ErrorActionPreference = 'Stop'
$target = $env:NAIFY_UPDATE_TARGET
$staged = $env:NAIFY_UPDATE_STAGED
$backup = $target + '.naify-previous.exe'
$log = $env:NAIFY_UPDATE_LOG
$replaced = $false
try {
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    $old = Get-Process -Id ([int]$env:NAIFY_UPDATE_PID) -ErrorAction SilentlyContinue
    if ($null -ne $old -and -not $old.WaitForExit(60000)) {
        throw 'Naify did not exit'
    }
    # .NET 기반 해시 계산으로 PowerShell 모듈 의존성 제거.
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $stream = [System.IO.File]::OpenRead($staged)
        try {
            $hash = $sha256.ComputeHash($stream)
            $actual = [BitConverter]::ToString($hash).Replace('-', '').ToLowerInvariant()
        } finally {
            $stream.Dispose()
        }
    } finally {
        $sha256.Dispose()
    }
    if ($actual -ne $env:NAIFY_UPDATE_HASH) {
        throw 'Update integrity check failed'
    }
    while (-not $replaced) {
        try {
            [IO.File]::Replace($staged, $target, $backup)
            $replaced = $true
        } catch [IO.IOException] {
            if ([DateTime]::UtcNow -ge $deadline) { throw }
            Start-Sleep -Milliseconds 250
        }
    }
    $env:PYINSTALLER_RESET_ENVIRONMENT = '1'
    $newProcess = Start-Process -FilePath $target -WorkingDirectory ([IO.Path]::GetDirectoryName($target)) -PassThru -ErrorAction Stop
} catch {
    $message = $_.Exception.Message
    if ($replaced) {
        try {
            [IO.File]::Replace($backup, $target, $null)
            $message += ' | Previous executable restored'
        } catch {
            $message += ' | Rollback failed; backup retained'
        }
    }
    $message | Set-Content -LiteralPath $log -Encoding UTF8
    exit 1
} finally {
    if (Test-Path -LiteralPath $staged) {
        Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue
    }
}
("Update installed | PID " + $newProcess.Id) | Set-Content -LiteralPath $log -Encoding UTF8
"""


def replacement_command(plan: UpdatePlan, pid: int, log: Path) -> tuple[list[str], dict[str, str]]:
    """독립 교체 프로세스 명령 및 경로 환경 변수 구성."""
    powershell = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    encoded = base64.b64encode(REPLACE_SCRIPT.encode("utf-16-le")).decode("ascii")
    args = [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
    env = os.environ.copy()
    env.update({
        "NAIFY_UPDATE_TARGET": str(plan.target),
        "NAIFY_UPDATE_STAGED": str(plan.staged),
        "NAIFY_UPDATE_HASH": plan.sha256,
        "NAIFY_UPDATE_PID": str(pid),
        "NAIFY_UPDATE_LOG": str(log)
    })
    command = (args, env)

    return command


def launch_pending_update() -> None:
    """서버 종료 이후 독립 프로세스에서 EXE 교체 및 재실행."""
    global pending_update
    plan = pending_update
    if plan is None:
        return
    pending_update = None
    log = DATA_DIR / "update.log"
    try:
        args, env = replacement_command(plan, os.getpid(), log)
        # PyInstaller DLL 탐색 경로의 외부 시스템 프로세스 상속 방지.
        ctypes.windll.kernel32.SetDllDirectoryW(None)
        subprocess.Popen(
            args, env=env, cwd=plan.target.parent,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.DETACHED_PROCESS,
            close_fds=True
        )
    except (OSError, KeyError) as exc:
        try:
            log.write_text(f"Update helper failed | {type(exc).__name__}", encoding="utf-8")
            plan.staged.unlink(missing_ok=True)
        except OSError:
            pass
