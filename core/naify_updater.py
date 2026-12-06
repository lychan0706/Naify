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
from datetime import datetime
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
update_log_lock = threading.Lock()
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


def log_update(message: str, *, reset: bool = False) -> None:
    """실행 파일 교체 이전부터 디스크에 업데이트 단계 기록."""
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    line = f"[{timestamp}] {message}"
    try:
        with update_log_lock:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with (DATA_DIR / "update.log").open("w" if reset else "a", encoding="utf-8") as output:
                output.write(line + "\n")
    except OSError:
        print_log(content="Warning | update log unavailable")
    print_log(content=f"Update | {message}")


def describe_update_error(error: BaseException) -> str:
    """인증 정보와 외부 URL을 제외한 업데이트 오류 정보 반환."""
    detail = type(error).__name__
    if isinstance(error, httpx.HTTPStatusError):
        detail += f" | HTTP {error.response.status_code}"
    elif isinstance(error, OSError):
        detail += f" | errno={error.errno} | winerror={getattr(error, 'winerror', None)}"
    elif isinstance(error, ValueError):
        detail += f" | {error}"
    return detail


@dataclass(frozen=True)
class BuildInfo:
    """배포 커밋 및 워크플로 빌드 번호."""
    commit: str
    number: int
    channel: str = "development"
    version: str = ""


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


def parse_stable_version(version: Any) -> tuple[int, int, int] | None:
    """정식 릴리스 버전의 숫자 비교 키 반환."""
    if not isinstance(version, str) or re.fullmatch(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", version) is None:
        return None
    result = tuple(int(part) for part in version[1:].split("."))
    return result


def get_current_build() -> BuildInfo | None:
    """공식 Windows 개발 및 정식 빌드의 업데이트 채널 활성화."""
    build = None
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return build

    try:
        data = json.loads((RESOURCE_DIR / "build-info.json").read_text(encoding="utf-8-sig"))
        commit = data["commit"]
        number = data["number"]
        if (
            data["channel"] in ("development", "stable")
            and (data["channel"] == "development" or parse_stable_version(data.get("version")) is not None)
            and isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit)
            and type(number) is int and number > 0
        ):
            build = BuildInfo(commit, number, data["channel"], data.get("version", ""))
    except (OSError, ValueError, KeyError, TypeError):
        pass

    return build


def select_update(releases: Any, current: BuildInfo) -> UpdateInfo | None:
    """현재 채널에 속하는 최신 정식 버전 또는 개발 빌드 선택."""
    if not isinstance(releases, list):
        raise ValueError("Invalid release response")

    selected = None
    for release in releases:
        if not isinstance(release, dict) or release.get("draft") is not False:
            continue
        if release.get("prerelease") is not (current.channel == "development"):
            continue
        body = release.get("body")
        if not isinstance(body, str):
            continue
        match = UPDATE_METADATA_PATTERN.search(body)
        if match is None:
            continue

        number, commit, size, sha256 = match.groups()
        tag = release.get("tag_name")
        if current.channel == "stable":
            version = parse_stable_version(tag)
            previous = parse_stable_version(current.version)
            if version is None or previous is None or version <= previous:
                continue
            build = BuildInfo(commit, int(number), "stable", tag)
        else:
            if tag != f"dev-{commit[:7]}" or int(number) <= current.number:
                continue
            build = BuildInfo(commit, int(number))
        expected_size = int(size)
        if (
            build.commit == current.commit
            or release.get("target_commitish") != commit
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
                if selected is None or (
                    parse_stable_version(build.version) > parse_stable_version(selected.build.version)
                    if current.channel == "stable" else build.number > selected.build.number
                ):
                    selected = UpdateInfo(build, url, expected_size, sha256)
                break

    return selected


def check_for_update(current: BuildInfo) -> UpdateInfo | None:
    """고정 저장소의 공개 개발 릴리스 조회."""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Naify-Updater"}
    if current.channel == "stable":
        # 개발 사전 릴리스가 목록을 채워도 최신 정식 릴리스 조회 가능.
        response = httpx.get(RELEASES_URL + "/latest", headers=headers, timeout=10.0)
        if response.status_code == 404:
            return None
        response.raise_for_status()
        releases = [response.json()]
    else:
        response = httpx.get(RELEASES_URL, params={"per_page": 30}, headers=headers, timeout=10.0)
        response.raise_for_status()
        releases = response.json()
    update = select_update(releases, current)

    return update


def download_update(update: UpdateInfo, target: Path) -> UpdatePlan:
    """동일 디렉터리 다운로드 및 크기·SHA-256·PE 헤더 검증."""
    descriptor, name = tempfile.mkstemp(prefix=".naify-", suffix=".update", dir=target.parent)
    staged = Path(name)
    digest = hashlib.sha256()
    count = 0
    plan = None
    set_update_progress("downloading", 0, update.size)
    log_update(f"Downloading {update.build.commit[:7]} | {update.size} bytes")
    try:
        with os.fdopen(descriptor, "wb") as output:
            with httpx.stream(
                "GET", update.url, follow_redirects=True,
                timeout=httpx.Timeout(60.0, connect=10.0)
            ) as response:
                response.raise_for_status()
                for chunk in response.iter_bytes(chunk_size=64 * 1024):
                    count += len(chunk)
                    if count > update.size:
                        raise ValueError("Update size exceeds expected size")
                    digest.update(chunk)
                    output.write(chunk)
                    set_update_progress("downloading", count, update.size)
            output.flush()
            os.fsync(output.fileno())

        log_update(f"Download complete | {count} bytes")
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
        log_update("Size, SHA-256 and PE header verified")
    except (httpx.HTTPError, OSError, ValueError):
        log_update(f"Download interrupted | {count}/{update.size} bytes received")
        raise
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
$ready = $env:NAIFY_UPDATE_READY
$replaced = $false
$old = $null
$newProcess = $null
$startupReady = $staged + '.startup'
function Write-UpdateLog([string]$message) {
    $line = '[' + [DateTime]::Now.ToString('yyyy-MM-dd HH:mm:ss.fff') + '] ' + $message + [Environment]::NewLine
    for ($attempt = 0; $attempt -lt 10; $attempt++) {
        try {
            [IO.File]::AppendAllText($log, $line, [Text.UTF8Encoding]::new($false))
            return
        } catch [IO.IOException] {
            Start-Sleep -Milliseconds 50
        }
    }
    [Console]::Error.WriteLine($line)
}
try {
    Write-UpdateLog ('Helper started | PID ' + $PID)
    $old = Get-Process -Id ([int]$env:NAIFY_UPDATE_PID) -ErrorAction SilentlyContinue
    # 기존 프로세스 핸들의 선확보 및 시작 신호 기록.
    if ($null -ne $old) { $null = $old.Handle }
    [IO.File]::WriteAllText($ready, 'ready')
    Write-UpdateLog 'Waiting for Naify to finish queued work and exit'
    if ($null -ne $old) { $old.WaitForExit() }
    Write-UpdateLog 'Naify application process exited'
    # .NET 기반 재검증 및 기존 파일 교체 이전의 무결성 확인.
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        $stream = [IO.File]::OpenRead($staged)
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
    Write-UpdateLog 'Staged executable SHA-256 verified'
    $deadline = [DateTime]::UtcNow.AddSeconds(60)
    $retryLogged = $false
    while (-not $replaced) {
        try {
            [IO.File]::Replace($staged, $target, $backup)
            $replaced = $true
        } catch {
            $cause = $_.Exception
            while ($null -ne $cause.InnerException) { $cause = $cause.InnerException }
            if (($cause -isnot [IO.IOException] -and $cause -isnot [UnauthorizedAccessException]) -or [DateTime]::UtcNow -ge $deadline) { throw }
            if (-not $retryLogged) {
                Write-UpdateLog ('Executable locked; retrying | ' + $cause.GetType().Name)
                $retryLogged = $true
            }
            Start-Sleep -Milliseconds 250
        }
    }
    Write-UpdateLog 'Executable replaced; previous executable backed up'
    $env:PYINSTALLER_RESET_ENVIRONMENT = '1'
    if ($env:NAIFY_UPDATE_VERIFY_STARTUP -eq '1') {
        $env:NAIFY_UPDATE_STARTUP_READY = $startupReady
    }
    $newProcess = Start-Process -FilePath $target -WorkingDirectory ([IO.Path]::GetDirectoryName($target)) -PassThru -ErrorAction Stop
    if ($env:NAIFY_UPDATE_VERIFY_STARTUP -eq '1') {
        $startupDeadline = [DateTime]::UtcNow.AddSeconds(60)
        while (-not (Test-Path -LiteralPath $startupReady)) {
            if ($newProcess.HasExited -or [DateTime]::UtcNow -ge $startupDeadline) {
                throw 'Updated Naify failed to initialize'
            }
            Start-Sleep -Milliseconds 250
        }
        if ([IO.File]::ReadAllText($startupReady) -ne 'ready') { throw 'Invalid startup confirmation' }
        Write-UpdateLog 'Updated server startup confirmed'
    }
    Write-UpdateLog ('Update installed | PID ' + $newProcess.Id)
} catch {
    $message = $_.Exception.Message
    if ($replaced) {
        try {
            if ($null -ne $newProcess -and -not $newProcess.HasExited) {
                & "$env:SystemRoot\System32\taskkill.exe" /PID $newProcess.Id /T /F | Out-Null
                $null = $newProcess.WaitForExit(10000)
            }
            [IO.File]::Replace($backup, $target, $null)
            $message += ' | Previous executable restored'
        } catch {
            $message += ' | Rollback failed; backup retained'
        }
    }
    Write-UpdateLog ('Update failed | ' + $message)
    [Console]::Error.WriteLine($_.ToString())
    exit 1
} finally {
    if ($null -ne $old) { $old.Dispose() }
    if ($null -ne $newProcess) { $newProcess.Dispose() }
    Remove-Item -LiteralPath $startupReady -Force -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $ready) {
        Remove-Item -LiteralPath $ready -Force -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $staged) {
        Remove-Item -LiteralPath $staged -Force -ErrorAction SilentlyContinue
    }
}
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
        "NAIFY_UPDATE_LOG": str(log),
        "NAIFY_UPDATE_READY": str(plan.staged.with_suffix(".ready")),
        "PYINSTALLER_RESET_ENVIRONMENT": "1"
    })
    command = (args, env)

    return command


def start_update_helper(plan: UpdatePlan) -> None:
    """교체 프로세스의 시작 확인 이후에만 안전 종료 허용.

    Args:
        plan: 다운로드 및 무결성 검증을 완료한 실행 파일 교체 계획.

    Raises:
        OSError: 교체 프로세스 실행 또는 시작 신호 확인 실패.
    """
    log = DATA_DIR / "update.log"
    ready = plan.staged.with_suffix(".ready")
    process: subprocess.Popen | None = None
    started = False
    try:
        args, env = replacement_command(plan, os.getpid(), log)
        env["NAIFY_UPDATE_VERIFY_STARTUP"] = "1"
        log_update("Starting PowerShell helper")
        # 외부 시스템 프로세스 실행 동안 PyInstaller DLL 탐색 경로 초기화.
        kernel = ctypes.windll.kernel32
        if not kernel.SetDllDirectoryW(None):
            raise ctypes.WinError()
        try:
            with (DATA_DIR / "update-helper.log").open("wb") as diagnostics:
                process = subprocess.Popen(
                    args, env=env, cwd=plan.target.parent,
                    stdin=subprocess.DEVNULL, stdout=diagnostics, stderr=subprocess.STDOUT,
                    creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True
                )
        finally:
            if getattr(sys, "frozen", False):
                kernel.SetDllDirectoryW(str(RESOURCE_DIR))
        log_update(f"Helper spawned | PID {process.pid}")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if process.poll() is not None:
                log_update(f"Helper exited before readiness | exit={process.returncode}")
                raise OSError("Update helper exited before readiness")
            try:
                confirmed = ready.read_text(encoding="ascii") == "ready"
            except (OSError, UnicodeError):
                confirmed = False
            if confirmed:
                started = True
                log_update("Helper ready; graceful shutdown permitted")
                break
            time.sleep(0.1)
        if not started:
            log_update("Helper readiness timeout")
            raise OSError("Update helper readiness timeout")
    except (OSError, KeyError, ValueError) as exc:
        log_update(f"Helper launch failed | {describe_update_error(exc)}")
        raise OSError("Update helper failed to start; see update.log and update-helper.log") from exc
    finally:
        if not started:
            if process is not None and process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    log_update("Warning | helper termination not confirmed")
            for path in (ready, plan.staged):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    log_update("Warning | temporary file cleanup failed")
