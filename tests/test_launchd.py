from __future__ import annotations

import os
import plistlib
import time
from datetime import datetime, timedelta, timezone

import pytest

from conftest import LaunchctlRecorder
from sb import launchd
from sb.config import Config
from sb.launchd import (bot_label, bot_plist, install_agent, is_loaded, kick_if_due, plist_path, remove_agent,
                        routine_label, routine_plist)
from sb.state import local_get, local_set

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=KST)
UID = os.getuid()


def test_routine_plist(tmp_path):
    p = routine_plist(tmp_path, "personal")
    assert p["Label"] == "dev.second-brain.personal.routine"
    assert p["ProgramArguments"] == [str(tmp_path / ".second-brain/bin/sb-launcher"), "/usr/bin/python3",
                                     str(tmp_path / ".second-brain/app/bin/sb"), "routine", "run"]
    assert p["EnvironmentVariables"]["SB_DISABLE_HOOKS"] == "1"
    assert p["EnvironmentVariables"]["PATH"].startswith(f"{tmp_path}/.local/bin:")
    assert p["WorkingDirectory"] == str(tmp_path / ".second-brain/run") and p["ProcessType"] == "Background"
    assert p["StandardOutPath"].endswith("logs/routine-launchd.log")
    for key in ("RunAtLoad", "StartInterval", "KeepAlive"):
        assert key not in p


def test_bot_plist(tmp_path):
    p = bot_plist(tmp_path, "work")
    assert p["Label"] == "dev.second-brain.work.bot" and p["ThrottleInterval"] == 30
    assert p["ProgramArguments"][-2:] == ["bot", "run"] and p["StandardErrorPath"].endswith("bot-launchd.log")


def test_install_agent_calls(tmp_path):
    rec = LaunchctlRecorder()
    line = install_agent(routine_plist(tmp_path, "personal"), tmp_path, run=rec)
    path = tmp_path / "Library/LaunchAgents/dev.second-brain.personal.routine.plist"
    assert rec.calls == [["launchctl", "bootout", f"gui/{UID}/dev.second-brain.personal.routine"],
                         ["launchctl", "bootstrap", f"gui/{UID}", str(path)]]
    assert plistlib.loads(path.read_bytes())["Label"] == "dev.second-brain.personal.routine"
    assert line.startswith("LaunchAgent 등록:")
    assert (tmp_path / ".second-brain" / "logs").is_dir() and (tmp_path / ".second-brain" / "run").is_dir()


def test_install_agent_bootstrap_fails(tmp_path):
    rec = LaunchctlRecorder(returncode=5)
    line = install_agent(routine_plist(tmp_path, "personal"), tmp_path, run=rec, sleep=lambda _: None)
    assert line.startswith("경고:") and "종료 코드 5" in line
    assert [c[1] for c in rec.calls] == ["bootout"] + ["bootstrap"] * launchd.BOOTSTRAP_TRIES


def test_remove_agent(tmp_path):
    rec = LaunchctlRecorder()
    assert remove_agent("dev.second-brain.personal.bot", tmp_path, run=rec) is None and rec.calls == []
    install_agent(bot_plist(tmp_path, "personal"), tmp_path, run=rec)
    assert remove_agent("dev.second-brain.personal.bot", tmp_path, run=rec) == "LaunchAgent 지움: dev.second-brain.personal.bot"
    assert not (tmp_path / "Library/LaunchAgents/dev.second-brain.personal.bot.plist").exists()


def test_is_loaded():
    assert is_loaded("x", run=LaunchctlRecorder(0)) is True
    assert is_loaded("x", run=LaunchctlRecorder(113)) is False


@pytest.fixture
def kenv(tmp_path):
    brain = tmp_path / "brain"
    brain.mkdir()
    return Config("personal", "mac-mini-seongmin", brain, None), tmp_path / "sbh"


def test_kick_if_due(kenv):
    cfg, home = kenv
    rec = LaunchctlRecorder()
    assert kick_if_due(cfg, NOW, home, popen=rec) is True
    assert rec.calls[-1][-1] == f"gui/{UID}/dev.second-brain.personal.routine" and rec.calls[-1][1] == "kickstart"
    assert kick_if_due(cfg, NOW + timedelta(minutes=4), home, popen=rec) is False
    assert kick_if_due(cfg, NOW + timedelta(minutes=6), home, popen=rec) is True
    assert len(rec.calls) == 2 and local_get(cfg, "last-kick", home) == (NOW + timedelta(minutes=6)).isoformat()


def test_kick_skipped_when_done(kenv):
    cfg, home = kenv
    local_set(cfg, "done", "2026-12-07", home)
    rec = LaunchctlRecorder()
    assert kick_if_due(cfg, NOW, home, popen=rec) is False
    assert rec.calls == [] and not (cfg.brain_root / "state").exists()
    assert kick_if_due(cfg, NOW + timedelta(days=1), home, popen=rec) is True  # 다음 날은 깨운다


def test_kick_writes_probe(kenv):
    cfg, home = kenv
    rec = LaunchctlRecorder()
    kick_if_due(cfg, NOW, home, popen=rec)
    kick_if_due(cfg, NOW + timedelta(minutes=6), home, popen=rec)
    probe = cfg.brain_root / "state" / "probe"
    assert sorted(p.name for p in probe.iterdir()) == ["mac-mini-seongmin-a.json", "mac-mini-seongmin-b.json"]


def test_kick_probe_timeout_still_kicks(kenv, monkeypatch):
    cfg, home = kenv
    monkeypatch.setattr(launchd, "PROBE_BUDGET", 0.2)
    monkeypatch.setattr(launchd.drive, "write_probe", lambda *a, **k: time.sleep(2))
    rec = LaunchctlRecorder()
    start = time.monotonic()
    assert kick_if_due(cfg, NOW, home, popen=rec) is True
    assert time.monotonic() - start < 1.0 and len(rec.calls) == 1


def test_kick_probe_oserror_still_kicks(kenv, monkeypatch):
    cfg, home = kenv

    def broken(*a, **k):
        raise PermissionError("no")
    monkeypatch.setattr(launchd.drive, "write_probe", broken)
    rec = LaunchctlRecorder()
    assert kick_if_due(cfg, NOW, home, popen=rec) is True and len(rec.calls) == 1


def test_kick_brain_missing(tmp_path):
    cfg = Config("personal", "d", tmp_path / "nope", None)
    rec = LaunchctlRecorder()
    assert kick_if_due(cfg, NOW, tmp_path / "sbh", popen=rec) is True
    assert len(rec.calls) == 1 and not (tmp_path / "nope").exists()


def test_routine_label():
    assert routine_label("work") == "dev.second-brain.work.routine"


def test_bot_plist_restarts_only_on_failure(tmp_path):
    """리뷰 1-6: stub 봇(0으로 끝남)이 30초마다 다시 뜨지 않는다. 비정상 종료만 다시 띄운다."""
    p = bot_plist(tmp_path, "work")
    assert p["KeepAlive"] == {"SuccessfulExit": False} and p["ThrottleInterval"] == 30
    from sb import bot
    assert bot.main([]) == 0


def test_plists_use_given_app(tmp_path):
    """리뷰 2-3: install이 받은 app 경로의 bin/sb를 쓴다."""
    app = tmp_path / "elsewhere" / "app"
    assert routine_plist(tmp_path, "personal", app)["ProgramArguments"][2] == str(app / "bin" / "sb")
    assert bot_plist(tmp_path, "personal", app)["ProgramArguments"][2] == str(app / "bin" / "sb")


def test_install_agent_same_plist_keeps_running_job(tmp_path):
    """리뷰 2-9: plist가 같고 올라가 있으면 bootout하지 않는다(도는 루틴을 죽이지 않음)."""
    rec = LaunchctlRecorder()
    install_agent(routine_plist(tmp_path, "personal"), tmp_path, run=rec)
    rec.calls.clear()
    line = install_agent(routine_plist(tmp_path, "personal"), tmp_path, run=rec)
    assert [c[1] for c in rec.calls] == ["print"] and line.startswith("LaunchAgent 그대로:")
    rec.calls.clear()
    not_loaded = LaunchctlRecorder(returncode=113)
    install_agent(routine_plist(tmp_path, "personal"), tmp_path, run=not_loaded)
    assert [c[1] for c in not_loaded.calls][:2] == ["print", "bootstrap"]
    rec.calls.clear()
    plist = routine_plist(tmp_path, "personal")
    plist["EnvironmentVariables"]["LANG"] = "ko_KR.UTF-8"
    install_agent(plist, tmp_path, run=rec)
    assert [c[1] for c in rec.calls] == ["bootout", "bootstrap"]



def test_install_agent_restart_relaunches_same_plist(tmp_path):
    """리뷰 3-1: 봇처럼 오래 도는 agent는 plist가 같아도 kickstart -k로 다시 띄운다."""
    rec = LaunchctlRecorder()
    install_agent(bot_plist(tmp_path, "personal"), tmp_path, run=rec, restart=True)
    rec.calls.clear()
    line = install_agent(bot_plist(tmp_path, "personal"), tmp_path, run=rec, restart=True)
    assert rec.calls == [["launchctl", "print", f"gui/{UID}/dev.second-brain.personal.bot"],
                         ["launchctl", "kickstart", "-k", f"gui/{UID}/dev.second-brain.personal.bot"]]
    assert line.startswith("LaunchAgent 다시 띄움:")


def test_kick_skipped_when_failed_or_old_version_today(kenv):
    """리뷰 3-10: 오늘 실패했거나 오래된 버전으로 멈춘 날에는 깨우지 않는다."""
    from sb import __version__
    cfg, home = kenv
    rec = LaunchctlRecorder()
    local_set(cfg, "failed", "2026-12-07", home)
    assert kick_if_due(cfg, NOW, home, popen=rec) is False
    local_set(cfg, "failed", "2026-12-06", home)
    local_set(cfg, "old-version", f"2026-12-07 {__version__}", home)
    assert kick_if_due(cfg, NOW, home, popen=rec) is False and rec.calls == []
    local_set(cfg, "old-version", "2026-12-07 0.0.1", home)  # 그 뒤 sb를 갱신했으면 깨운다
    assert kick_if_due(cfg, NOW, home, popen=rec) is True


# ---- 리뷰 4-5 불변식: job을 멈추는 명령(bootout, kickstart -k)은 같은 기기 flock을 쥔 동안에만 나간다 ----

from sb.lock import LockBusy, local_lock  # noqa: E402

_KILLS = (("bootout",), ("kickstart", "-k"))


class GuardChecker(LaunchctlRecorder):
    """멈추는 명령이 올 때마다 flock이 쥐어져 있는지(우리가 못 잡는지) 본다."""

    def __init__(self, home, returncode=0, loaded=True):
        super().__init__(returncode)
        self.home = home
        self.loaded = loaded
        self.kills = 0

    def __call__(self, argv, **kw):
        r = super().__call__(argv, **kw)
        if any(tuple(argv[1:1 + len(k)]) == k for k in _KILLS):
            self.kills += 1
            with pytest.raises(LockBusy):
                local_lock("personal", self.home / ".second-brain").close()
        if argv[1] == "print" and not self.loaded:
            r.returncode = 113
        return r


def _scenarios(home):
    changed = routine_plist(home, "personal")
    changed["EnvironmentVariables"]["LANG"] = "C"
    return {
        "routine-new": lambda run: install_agent(routine_plist(home, "personal"), home, run=run),
        "routine-changed": lambda run: install_agent(changed, home, run=run),
        "bot-restart": lambda run: install_agent(bot_plist(home, "personal"), home, run=run, restart=True),
        "bot-remove": lambda run: remove_agent(bot_label("personal"), home, run=run),
    }


@pytest.mark.parametrize("name", ["routine-new", "routine-changed", "bot-restart", "bot-remove"])
def test_every_stop_is_guarded(tmp_path, name):
    install_agent(routine_plist(tmp_path, "personal"), tmp_path, run=LaunchctlRecorder())
    install_agent(bot_plist(tmp_path, "personal"), tmp_path, run=LaunchctlRecorder())
    if name == "routine-new":
        plist_path(tmp_path, routine_label("personal")).unlink()
    checker = GuardChecker(tmp_path)
    _scenarios(tmp_path)[name](checker)
    assert checker.kills >= 1


@pytest.mark.parametrize("name", ["routine-new", "routine-changed", "bot-restart", "bot-remove"])
def test_no_stop_while_routine_changes_storage(tmp_path, name):
    """루틴·봇이 flock을 쥔 동안에는 멈추는 명령을 보내지 않고, plist 파일도 그대로 두며, 경고 줄을 돌려준다."""
    install_agent(routine_plist(tmp_path, "personal"), tmp_path, run=LaunchctlRecorder())
    install_agent(bot_plist(tmp_path, "personal"), tmp_path, run=LaunchctlRecorder())
    if name == "routine-new":
        plist_path(tmp_path, routine_label("personal")).unlink()
    agents = tmp_path / "Library" / "LaunchAgents"
    before = {p.name: p.read_bytes() for p in agents.iterdir()}
    held = local_lock("personal", tmp_path / ".second-brain")  # 도는 루틴
    try:
        rec = LaunchctlRecorder()
        line = _scenarios(tmp_path)[name](rec)
    finally:
        held.close()
    assert not any(tuple(c[1:1 + len(k)]) == k for c in rec.calls for k in _KILLS)
    assert line.startswith("경고:") and "sb install을 다시" in line
    assert {p.name: p.read_bytes() for p in agents.iterdir()} == before


# ---- D91: launchd 실행은 모두 sb-launcher를 거친다 ----

REPO = __import__("pathlib").Path(__file__).resolve().parent.parent


def _app_with_launcher(tmp_path, text=None):
    app = tmp_path / "app"
    (app / "launcher").mkdir(parents=True)
    src = (REPO / "launcher" / "sb-launcher.c").read_text(encoding="utf-8") if text is None else text
    (app / "launcher" / "sb-launcher.c").write_text(src, encoding="utf-8")
    return app


@pytest.mark.parametrize("plist", [routine_plist, bot_plist])
def test_every_agent_goes_through_launcher(tmp_path, plist):
    """LaunchAgent가 python을 바로 띄우면 TCC가 brain 읽기를 막는다. 모든 plist의 첫 프로그램은 sb-launcher다."""
    args = plist(tmp_path, "personal")["ProgramArguments"]
    assert args[0] == str(launchd.launcher_path(tmp_path)) and args[1] == launchd.PYTHON


def test_build_launcher_builds_signs_and_skips_same_source(tmp_path):
    from conftest import FakeBuildTools
    app, tools = _app_with_launcher(tmp_path), FakeBuildTools()
    ok, line = launchd.build_launcher(app, tmp_path, run=tools)
    dst = launchd.launcher_path(tmp_path)
    assert ok and line == f"launchd 실행 파일 만듦: {dst}" and os.access(str(dst), os.X_OK)
    assert [c[0] for c in tools.calls] == ["cc", "codesign"]
    assert tools.calls[1][-1].endswith(".sb-launcher.tmp") and launchd.LAUNCHER_ID in tools.calls[1]
    assert not dst.with_name(".sb-launcher.tmp").exists()
    tools.calls.clear()
    ok, line = launchd.build_launcher(app, tmp_path, run=tools)  # 같은 소스: 서명이 바뀌지 않게 다시 빌드하지 않는다
    assert ok and line.startswith("launchd 실행 파일 그대로") and tools.calls == []


def test_build_launcher_rebuilds_on_changed_source_and_warns(tmp_path):
    from conftest import FakeBuildTools
    tools = FakeBuildTools()
    launchd.build_launcher(_app_with_launcher(tmp_path), tmp_path, run=tools)
    app2 = tmp_path / "v2"
    (app2 / "launcher").mkdir(parents=True)
    (app2 / "launcher" / "sb-launcher.c").write_text("int main(void){return 0;}\n", encoding="utf-8")
    ok, line = launchd.build_launcher(app2, tmp_path, run=tools)
    assert ok and "서명이 바뀜" in line and [c[0] for c in tools.calls] == ["cc", "codesign"] * 2


@pytest.mark.parametrize("failing", ["cc", "codesign"])
def test_build_launcher_failure(tmp_path, failing):
    """만들지 못하면: 있던 실행 파일이 없으면 False, 있으면 그것을 쓴다. 반쯤 만든 파일은 남기지 않는다."""
    from conftest import FakeBuildTools
    app = _app_with_launcher(tmp_path)
    ok, line = launchd.build_launcher(app, tmp_path, run=FakeBuildTools(fail=[failing]))
    dst = launchd.launcher_path(tmp_path)
    assert not ok and line.startswith("경고:") and failing in line and not dst.exists()
    assert not dst.with_name(".sb-launcher.tmp").exists()
    assert launchd.build_launcher(app, tmp_path, run=FakeBuildTools())[0]
    (app / "launcher" / "sb-launcher.c").write_text("changed", encoding="utf-8")
    ok, line = launchd.build_launcher(app, tmp_path, run=FakeBuildTools(fail=[failing]))
    assert ok and "있던 실행 파일을 그대로 씀" in line and os.access(str(dst), os.X_OK)


def test_build_launcher_missing_tool(tmp_path):
    def no_cc(argv, **kw):
        raise FileNotFoundError(2, "No such file", argv[0])
    ok, line = launchd.build_launcher(_app_with_launcher(tmp_path), tmp_path, run=no_cc)
    assert not ok and "cc" in line and "종료 코드 None" in line


@pytest.mark.skipif(not __import__("shutil").which("cc"), reason="cc 없음")
def test_real_launcher_passes_exit_code_and_signals(tmp_path):
    """진짜로 빌드한 sb-launcher: 자식의 종료 코드를 돌려주고, 신호로 끝나면 128+신호, 못 띄우면 127."""
    import signal
    import subprocess
    ok, line = launchd.build_launcher(_app_with_launcher(tmp_path), tmp_path, run=subprocess.run)
    assert ok, line
    exe = str(launchd.launcher_path(tmp_path))
    assert subprocess.run([exe, "/bin/sh", "-c", "exit 7"]).returncode == 7
    assert subprocess.run([exe, "/nonexistent"], capture_output=True).returncode == 127
    assert subprocess.run([exe, "/bin/sh", "-c", "kill -TERM $$"]).returncode == 128 + signal.SIGTERM
    ready = tmp_path / "ready"
    p = subprocess.Popen([exe, "/bin/sh", "-c", f"trap 'exit 3' TERM; touch '{ready}'; while :; do sleep 0.05; done"])
    deadline = time.monotonic() + 5
    while not ready.exists() and time.monotonic() < deadline:  # 자식이 trap을 건 뒤에 보낸다
        time.sleep(0.02)
    p.send_signal(signal.SIGTERM)  # launchd가 launcher에 보낸 TERM은 자식에 넘어간다
    assert p.wait(timeout=5) == 3


def test_build_launcher_rebuilds_when_build_recipe_changes(tmp_path, monkeypatch):
    """소스가 같아도 빌드 방법(서명 식별자·플래그)이 바뀌면 다시 빌드한다."""
    from conftest import FakeBuildTools
    app, tools = _app_with_launcher(tmp_path), FakeBuildTools()
    launchd.build_launcher(app, tmp_path, run=tools)
    monkeypatch.setattr(launchd, "LAUNCHER_ID", "dev.second-brain.launcher2")
    ok, line = launchd.build_launcher(app, tmp_path, run=tools)
    assert ok and line.startswith("launchd 실행 파일 만듦") and [c[0] for c in tools.calls] == ["cc", "codesign"] * 2


def test_build_launcher_warns_when_replacing_without_stamp(tmp_path):
    """지문 파일이 없어져도, 있던 실행 파일을 바꾸면 서명이 바뀐다고 알린다."""
    from conftest import FakeBuildTools
    app = _app_with_launcher(tmp_path)
    launchd.build_launcher(app, tmp_path, run=FakeBuildTools())
    launchd.launcher_path(tmp_path).with_name("sb-launcher.sha256").unlink()
    ok, line = launchd.build_launcher(app, tmp_path, run=FakeBuildTools())
    assert ok and "서명이 바뀜" in line


@pytest.mark.skipif(not __import__("shutil").which("cc"), reason="cc 없음")
def test_real_launcher_never_drops_early_signal(tmp_path):
    """띄우자마자 온 TERM도 잃지 않는다(띄우는 동안 신호를 막아 둠). 잃으면 launcher가 끝나지 않는다."""
    import subprocess
    ok, line = launchd.build_launcher(_app_with_launcher(tmp_path), tmp_path, run=subprocess.run)
    assert ok, line
    exe = str(launchd.launcher_path(tmp_path))
    for _ in range(30):
        p = subprocess.Popen([exe, "/bin/sleep", "30"])
        p.terminate()
        # 143: 자식에게 넘겨 자식이 끝남. -15: 신호를 막기 전(main 전)에 와서 launcher가 죽음, 아직 자식은 없다.
        # 어느 쪽이든 곧 끝난다. 잃으면(전의 버그) sleep 30이 끝날 때까지 기다리다 시간 초과다.
        assert p.wait(timeout=5) in (143, -15)
