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
    assert p["ProgramArguments"] == ["/usr/bin/python3", str(tmp_path / ".second-brain/app/bin/sb"), "routine", "run"]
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
    assert routine_plist(tmp_path, "personal", app)["ProgramArguments"][1] == str(app / "bin" / "sb")
    assert bot_plist(tmp_path, "personal", app)["ProgramArguments"][1] == str(app / "bin" / "sb")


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
