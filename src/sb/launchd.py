"""루틴·봇 LaunchAgent와 Stop hook 깨우기 (D86, 결정 A).

루틴 LaunchAgent에는 자동 실행(RunAtLoad·StartInterval·KeepAlive)이 없다. Stop hook이 수집함에 쓴 뒤
5분에 한 번 probe를 쓰고 `launchctl kickstart`로 깨운다. 이미 도는 job에 kickstart하면 launchd가 아무것도
하지 않는다(`-k` 없음). docs/notes/routine-probe.md 3절에서 Claude Code가 띄운 프로세스의 kickstart를 확인했다.

LaunchAgent·doctor는 python을 바로 띄우지 않고 전용 실행 파일 sb-launcher를 거친다 (D91). launchd가 띄운 python은
macOS TCC 때문에 iCloud Drive(brain)와 데스크탑을 읽지 못한다(routine-probe.md 6절). sb install이 설치본의
launcher/sb-launcher.c를 기기에서 빌드하고 ad-hoc 서명해 ~/.second-brain/bin/sb-launcher에 둔다.
"""
from __future__ import annotations

import hashlib
import os
import plistlib
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional, Tuple

from sb import drive
from sb.config import SB_HOME, Config
from sb.fsio import atomic_write_text
from sb.lock import LockBusy, local_lock
from sb.session_start import call_within
from sb.state import local_get, local_set

LABEL_PREFIX = "dev.second-brain"
KICK_INTERVAL = 300
PROBE_BUDGET = 2.0  # hook timeout 10초 중 수집 5초를 뺀 안
BOOTSTRAP_TRIES = 3

LAUNCHER_SRC = Path("launcher") / "sb-launcher.c"  # 설치본 기준
LAUNCHER_ID = "dev.second-brain.launcher"  # ad-hoc 서명 식별자
PYTHON = "/usr/bin/python3"

# 테스트가 바꿔 끼우는 기본값 (진짜 launchctl·cc·codesign을 부르지 않게)
RUN: Callable = subprocess.run
POPEN: Callable = subprocess.Popen
TOOL_RUN: Callable = subprocess.run


def launcher_path(home: Path) -> Path:
    return Path(home) / ".second-brain" / "bin" / "sb-launcher"


def launched(home: Path, argv: list) -> list:
    """launchd 아래에서 argv(절대 경로 프로그램부터)를 sb-launcher로 감싼다. 모든 launchd 실행이 거친다 (D91)."""
    return [str(launcher_path(home)), *argv]


def build_launcher(app: Path, home: Path, run: Optional[Callable] = None) -> Tuple[bool, str]:
    """설치본의 sb-launcher.c를 빌드해 ~/.second-brain/bin/sb-launcher에 둔다. (쓸 수 있는 실행 파일이 있는지, 한 일 줄).
    소스와 빌드 방법(cc 플래그·서명 식별자)이 같으면 다시 빌드하지 않는다: 빌드할 때마다 서명(cdhash)이 바뀌어,
    기기에서 준 접근 권한이 풀리고 macOS가 다시 물을 수 있다. 둘 중 하나를 바꾸면 모든 기기가 다시 빌드한다.
    빌드에 실패하면 있던 실행 파일을 그대로 쓴다. 없으면 False."""
    run = run or TOOL_RUN
    src = Path(app) / LAUNCHER_SRC
    dst = launcher_path(home)
    stamp = dst.with_name(dst.name + ".sha256")
    tmp = dst.with_name(f".{dst.name}.tmp")
    steps = [["cc", "-O2", "-o", str(tmp), str(src)],
             ["codesign", "--force", "--sign", "-", "--identifier", LAUNCHER_ID, str(tmp)]]
    try:  # 소스와 빌드 방법(플래그·서명 식별자)이 같을 때만 그대로 쓴다
        digest = hashlib.sha256(src.read_bytes() + repr(steps).replace(str(tmp), "<out>").replace(str(src), "<src>")
                                .encode("utf-8")).hexdigest()
    except OSError as e:
        return dst.exists(), f"경고: launchd 실행 파일 소스를 읽지 못함 ({src}): {e}"
    try:
        built = stamp.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        built = None
    if built == digest and os.access(str(dst), os.X_OK):
        return True, f"launchd 실행 파일 그대로: {dst}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    replacing = dst.exists()
    for argv in steps:
        try:
            r = run(argv, capture_output=True, text=True)
            err = (r.stderr or "").strip()
            code = r.returncode
        except OSError as e:
            err, code = str(e), None
        if code != 0:
            try:
                tmp.unlink()
            except OSError:
                pass
            keep = " (있던 실행 파일을 그대로 씀)" if dst.exists() else ""
            return dst.exists(), f"경고: launchd 실행 파일을 만들지 못함 ({argv[0]}, 종료 코드 {code}){keep}: {err[-300:]}"
    os.replace(str(tmp), str(dst))
    atomic_write_text(stamp, digest + "\n")
    note = (" (새로 만들어 서명이 바뀜. macOS가 접근 권한을 다시 물을 수 있음: sb routine doctor --launchd로 확인)"
            if replacing else "")
    return True, f"launchd 실행 파일 만듦: {dst}{note}"


def routine_label(purpose: str) -> str:
    return f"{LABEL_PREFIX}.{purpose}.routine"


def bot_label(purpose: str) -> str:
    return f"{LABEL_PREFIX}.{purpose}.bot"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _base_plist(home: Path, label: str, args: list, log_name: str, app: Optional[Path] = None) -> dict:
    """app은 install이 받은 설치본 경로다(기본 ~/.second-brain/app). 그 안의 bin/sb를 부른다 (리뷰 2-3)."""
    home = Path(home)
    sb_home = home / ".second-brain"
    app = Path(app) if app is not None else sb_home / "app"
    return {
        "Label": label,
        "ProgramArguments": launched(home, [PYTHON, str(app / "bin" / "sb"), *args]),
        "WorkingDirectory": str(sb_home / "run"),
        "EnvironmentVariables": {
            "PATH": f"{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin",
            "SB_DISABLE_HOOKS": "1",
            "LANG": "en_US.UTF-8",
        },
        "StandardOutPath": str(sb_home / "logs" / log_name),
        "StandardErrorPath": str(sb_home / "logs" / log_name),
        "ProcessType": "Background",
    }


def routine_plist(home: Path, purpose: str, app: Optional[Path] = None) -> dict:
    """자동 실행 없음. 깨우는 것은 Stop hook뿐이다 (D86)."""
    return _base_plist(home, routine_label(purpose), ["routine", "run"], "routine-launchd.log", app)


def bot_plist(home: Path, purpose: str, app: Optional[Path] = None) -> dict:
    plist = _base_plist(home, bot_label(purpose), ["bot", "run"], "bot-launchd.log", app)
    # 비정상 종료만 다시 띄운다. 0으로 끝나면(stub, 설정 없음 등) 다시 띄우지 않는다 (리뷰 1-6).
    # SuccessfulExit는 RunAtLoad를 함께 뜻하므로 올릴 때 한 번은 돈다.
    plist["KeepAlive"] = {"SuccessfulExit": False}
    plist["ThrottleInterval"] = 30
    return plist


def plist_path(home: Path, label: str) -> Path:
    return Path(home) / "Library" / "LaunchAgents" / f"{label}.plist"


def _purpose_of(label: str) -> str:
    """`dev.second-brain.<purpose>.<kind>` → purpose."""
    return label[len(LABEL_PREFIX) + 1:].rsplit(".", 1)[0]


def _busy_line(label: str, action: str) -> str:
    return (f"경고: 같은 기기의 루틴·봇이 저장소를 바꾸는 중이라 {label}의 {action}을(를) 미룸."
            " 끝난 뒤 sb install을 다시 실행하세요")


def _stop_job(label: str, home: Path, work: Callable[[], None]) -> bool:
    """job을 멈추는 명령(bootout, kickstart -k)은 모두 이 안에서 보낸다 (리뷰 4-5).
    같은 기기 flock(루틴·봇이 저장소를 바꾸는 동안 쥠)을 잡은 동안에만 work를 한다. 그래서 저장소를 바꾸는 중인
    루틴·봇을 죽이지 않는다. 못 잡으면 work를 하지 않고 False. work는 그 뒤의 bootstrap까지 flock 안에서 한다."""
    try:
        guard = local_lock(_purpose_of(label), Path(home) / ".second-brain")
    except LockBusy:
        return False
    try:
        work()
    finally:
        guard.close()
    return True


def install_agent(plist: dict, home: Path, run: Optional[Callable] = None,
                  sleep: Callable[[float], None] = time.sleep, restart: bool = False) -> str:
    """plist를 쓰고 올린다. bootstrap 실패는 예외가 아니라 "경고: …" 줄이다.
    - plist가 같고 올라가 있으면 아무것도 하지 않는다. restart(봇)면 `kickstart -k`로 새 코드로 다시 띄운다 (리뷰 3-1).
    - plist가 같은데 내려가 있으면 bootstrap만 한다(멈출 job이 없음).
    - plist가 다르면 bootout → bootstrap. job을 멈추는 명령은 모두 _stop_job을 거친다: 같은 기기의 루틴·봇이
      저장소를 바꾸는 중이면 아무것도 바꾸지 않고(plist 파일도) 경고 줄을 돌려준다 (리뷰 2-9, 4-5)."""
    run = run or RUN
    label = plist["Label"]
    path = plist_path(home, label)
    text = plistlib.dumps(plist).decode("utf-8")
    try:
        same = path.read_text(encoding="utf-8") == text
    except (OSError, UnicodeDecodeError):
        same = False
    (Path(home) / ".second-brain" / "logs").mkdir(parents=True, exist_ok=True)
    (Path(home) / ".second-brain" / "run").mkdir(parents=True, exist_ok=True)
    result: dict = {}

    def bootstrap() -> None:
        last = None
        for i in range(BOOTSTRAP_TRIES):  # 방금 bootout한 job은 잠시 "Input/output error"(5)로 실패할 수 있다
            last = run(["launchctl", "bootstrap", _domain(), str(path)], capture_output=True, text=True)
            if last.returncode == 0:
                result["line"] = f"LaunchAgent 등록: {label} ({path})"
                return
            if i + 1 < BOOTSTRAP_TRIES:
                sleep(0.5)
        err = ((last.stderr or "") if last is not None else "").strip()
        result["line"] = (f"경고: LaunchAgent를 올리지 못함 ({label}, 종료 코드 "
                          f"{last.returncode if last else '?'}): {err}")

    if same:
        if not is_loaded(label, run=run):
            bootstrap()
            return result["line"]
        if not restart:
            return f"LaunchAgent 그대로: {label}"

        def relaunch() -> None:
            r = run(["launchctl", "kickstart", "-k", f"{_domain()}/{label}"], capture_output=True, text=True)
            result["line"] = (f"LaunchAgent 다시 띄움: {label}" if r.returncode == 0 else
                              f"경고: LaunchAgent를 다시 띄우지 못함 ({label}, 종료 코드 {r.returncode}):"
                              f" {(r.stderr or '').strip()}")
        if not _stop_job(label, home, relaunch):
            return _busy_line(label, "다시 띄우기")
        return result["line"]

    def replace() -> None:
        atomic_write_text(path, text)
        run(["launchctl", "bootout", f"{_domain()}/{label}"], capture_output=True, text=True)
        bootstrap()
    if not _stop_job(label, home, replace):
        return _busy_line(label, "갱신")
    return result["line"]


def remove_agent(label: str, home: Path, run: Optional[Callable] = None) -> Optional[str]:
    run = run or RUN
    path = plist_path(home, label)
    if not path.exists():
        return None

    def remove() -> None:
        run(["launchctl", "bootout", f"{_domain()}/{label}"], capture_output=True, text=True)
        path.unlink()
    if not _stop_job(label, home, remove):
        return _busy_line(label, "지우기")
    return f"LaunchAgent 지움: {label}"


def is_loaded(label: str, run: Optional[Callable] = None) -> bool:
    run = run or RUN
    try:
        return run(["launchctl", "print", f"{_domain()}/{label}"], capture_output=True, text=True).returncode == 0
    except OSError:
        return False


def kickstart(label: str, popen: Optional[Callable] = None) -> None:
    """기다리지 않는다. 이미 도는 job이면 launchd가 아무것도 하지 않는다."""
    popen = popen or POPEN
    popen(["launchctl", "kickstart", f"{_domain()}/{label}"], stdout=subprocess.DEVNULL,
          stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, start_new_session=True)


def kick_if_due(cfg: Config, now: datetime, sb_home: Optional[Path] = None, popen: Optional[Callable] = None) -> bool:
    """Stop hook이 수집함에 쓴 뒤 부른다. 오늘 끝났거나 5분 안에 깨웠으면 False. 깨웠으면 True."""
    sb_home = Path(sb_home) if sb_home is not None else SB_HOME
    today = now.date().isoformat()
    if local_get(cfg, "done", sb_home) == today:
        return False
    if local_get(cfg, "failed", sb_home) == today:  # 오늘 실패: 루틴이 어차피 failed-today로 끝난다 (리뷰 3-10)
        return False
    from sb import __version__
    if local_get(cfg, "old-version", sb_home) == f"{today} {__version__}":  # sb를 갱신하면 다시 깨운다
        return False
    last = local_get(cfg, "last-kick", sb_home)
    if last:
        try:
            elapsed = (now - datetime.fromisoformat(last)).total_seconds()
        except (ValueError, TypeError):
            elapsed = None
        if elapsed is not None and 0 <= elapsed < KICK_INTERVAL:
            return False
    local_set(cfg, "last-kick", now.isoformat(), sb_home)
    try:  # 멈춘 마운트에서 턴을 붙잡지 않는다. 못 쓰면 루틴이 앞 probe 없음으로 조용히 끝난다
        call_within(lambda: drive.write_probe(cfg, now, sb_home), PROBE_BUDGET, name="sb-probe")
    except OSError:
        pass
    kickstart(routine_label(cfg.purpose), popen)
    return True
