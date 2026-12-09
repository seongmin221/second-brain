from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from sb.config import Config
from sb import drive, waits
from sb.drive import NOT_CLOUD, check_access, is_uploaded, probe_path, write_probe
from sb.state import local_get

KST = timezone(timedelta(hours=9))
T0 = datetime(2026, 12, 7, 10, 0, tzinfo=KST)


@pytest.fixture
def env(tmp_path):
    brain = tmp_path / "brain"
    brain.mkdir()
    cfg = Config("personal", "mac-mini-seongmin", brain, None)
    return cfg, tmp_path / "sbh"


class Rec:
    def __init__(self, value):
        self.value = value
        self.paths = []

    def __call__(self, path):
        self.paths.append(path)
        return self.value


def test_write_probe_alternates(env):
    cfg, home = env
    slots = []
    for i in range(3):
        if i == 2:  # 판정할 칸(a)이 올라간 것을 본 뒤에만 a를 다시 쓴다 (리뷰 2-1)
            assert check_access(cfg, T0 + timedelta(minutes=9), home, uploaded=Rec(True)).ok
        p = write_probe(cfg, T0 + timedelta(minutes=5 * i), home)
        data = json.loads(p.read_text())
        assert set(data) == {"v", "device", "slot", "ts"} and data["device"] == "mac-mini-seongmin"
        slots.append(data["slot"])
        assert local_get(cfg, "probe-slot", home) == data["slot"]
        assert local_get(cfg, f"probe-ts-{data['slot']}", home) == data["ts"]
    assert slots == ["a", "b", "a"]
    assert p == cfg.brain_root / "state" / "probe" / "mac-mini-seongmin-a.json"


def test_write_probe_brain_missing(tmp_path):
    cfg = Config("personal", "d", tmp_path / "nope", None)
    assert write_probe(cfg, T0, tmp_path / "sbh") is None
    assert not (tmp_path / "nope").exists()


def test_write_waits_until_judged(env):
    """리뷰 2-1: 판정할 칸이 올라가기 전에는 새 probe로 덮어쓰지 않는다."""
    cfg, home = env
    assert write_probe(cfg, T0, home) is not None                         # a
    assert write_probe(cfg, T0 + timedelta(minutes=5), home) is not None  # b (앞 칸이 아직 없음)
    a = probe_path(cfg, "a").read_text()
    assert write_probe(cfg, T0 + timedelta(minutes=10), home) is None     # a가 판정 전 → 쓰지 않음
    assert check_access(cfg, T0 + timedelta(minutes=11), home, uploaded=Rec(False)).ok is False
    assert write_probe(cfg, T0 + timedelta(minutes=15), home) is None
    assert probe_path(cfg, "a").read_text() == a and local_get(cfg, "probe-slot", home) == "b"


def test_check_no_previous(env):
    cfg, home = env
    rec = Rec(True)
    acc = check_access(cfg, T0, home, uploaded=rec)
    assert not acc.ok and acc.reason == "앞 probe 없음"
    write_probe(cfg, T0, home)
    acc = check_access(cfg, T0 + timedelta(minutes=1), home, uploaded=rec)
    assert not acc.ok and acc.reason == "앞 probe 없음" and rec.paths == []


def test_check_uses_other_slot(env):
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    rec = Rec(True)
    acc = check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=rec)
    assert acc.ok and rec.paths == [probe_path(cfg, "a")]
    assert local_get(cfg, "probe-judged", home) == T0.isoformat()


def test_check_not_uploaded(env):
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    acc = check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=Rec(False))
    assert acc.state == "pending" and "업로드되지 않음" in acc.reason
    assert local_get(cfg, "probe-judged", home) is None


def test_check_unknown(env):
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    acc = check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=Rec(None))
    assert not acc.ok and "업로드 상태를 읽을 수 없음" in acc.reason


def test_check_ts_mismatch(env):
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    p = probe_path(cfg, "a")
    p.write_text(json.dumps({"v": 1, "device": "x", "slot": "a", "ts": "other"}))
    rec = Rec(True)
    acc = check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=rec)
    assert not acc.ok and rec.paths == []


def test_check_other_file_missing(env):
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    probe_path(cfg, "a").unlink()
    acc = check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=Rec(True))
    assert not acc.ok and "없음" in acc.reason


def _run(stdout="", code=0, exc=None):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        if exc is not None:
            raise exc
        return SimpleNamespace(returncode=code, stdout=stdout, stderr="")
    run.calls = calls
    return run


def test_is_uploaded_parses(tmp_path):
    p = tmp_path / "f"
    r = _run("true\n")
    assert is_uploaded(p, run=r) is True
    argv, kw = r.calls[0]
    assert argv[:3] == ["osascript", "-l", "JavaScript"] and argv[-1] == str(p) and kw["timeout"] == 10.0
    assert is_uploaded(p, run=_run("false\n")) is False
    assert is_uploaded(p, run=_run("none\n")) is None
    assert is_uploaded(p, run=_run("true\n", code=1)) is None
    assert is_uploaded(p, run=_run(exc=subprocess.TimeoutExpired("osascript", 10))) is None


def test_is_uploaded_local_file_is_none(tmp_path):
    """실제 osascript: 클라우드 밖 파일은 None (macOS에서만 의미가 있다)."""
    import shutil
    if shutil.which("osascript") is None:
        pytest.skip("osascript 없음")
    f = tmp_path / "x.txt"
    f.write_text("x")
    assert is_uploaded(f) is None


def test_continuous_work_passes(env):
    """리뷰 2-1 재현: 5분마다 깨우고 업로드에 30분 걸려도, 쉬지 않고 일하는 중에 판정이 통과한다."""
    cfg, home = env
    upload_delay = timedelta(minutes=30)
    passed = None
    for i in range(0, 25):
        now = T0 + timedelta(minutes=5 * i)
        write_probe(cfg, now, home)

        def uploaded(path, now=now):
            ts = datetime.fromisoformat(json.loads(path.read_text())["ts"])
            return now - ts >= upload_delay
        acc = check_access(cfg, now, home, uploaded=uploaded)
        assert acc.state != "unusable"
        if acc.ok:
            passed = now - T0
            break
    assert passed is not None and passed <= timedelta(minutes=35)


def test_check_stale_uploaded_probe(env):
    """올라갔어도 3시간 넘게 전에 쓴 probe는 지금 업로드된다는 증거가 아니다. 새 probe를 쓰게 한다."""
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    acc = check_access(cfg, T0 + timedelta(hours=3, minutes=1), home, uploaded=Rec(True))
    assert acc.state == "unusable" and "오래됨" in acc.reason
    assert write_probe(cfg, T0 + timedelta(hours=3, minutes=2), home) == probe_path(cfg, "a")


def test_unusable_probe_is_replaced(env):
    """앞 probe 파일이 없거나 ts가 다르면 기다려도 소용없으므로 새 probe를 쓰게 한다."""
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    probe_path(cfg, "a").unlink()
    assert not check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=Rec(True)).ok
    assert write_probe(cfg, T0 + timedelta(minutes=10), home) == probe_path(cfg, "a")



def test_check_without_record(env):
    """리뷰 3-9: record=False는 판정 상태(probe-judged, 처음 본 시각)를 바꾸지 않는다."""
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    before = sorted((p.name, p.read_text()) for p in (home / "state" / "personal").iterdir())
    check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=Rec(False), record=False)
    check_access(cfg, T0 + timedelta(minutes=7), home, uploaded=Rec(True), record=False)
    assert sorted((p.name, p.read_text()) for p in (home / "state" / "personal").iterdir()) == before


def test_check_not_cloud_reason(env):
    """리뷰 1-5: isUploaded가 None이면 원인(클라우드 파일이 아님)을 말한다. ok로 바꾸지 않는다."""
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    acc = check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=Rec(None))
    assert acc.state == "pending" and acc.reason == NOT_CLOUD


def test_wait_resets_for_new_probe(env):
    """기다린 시간은 probe마다 따로 잰다. 새 probe로 바뀌면 다시 0부터."""
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    for i in range(6):
        check_access(cfg, T0 + timedelta(minutes=6 + 5 * i), home, uploaded=Rec(False))
    assert waits.peek(cfg, drive.PROBE_WAIT, sb_home=home).waited == 25 * 60
    probe_path(cfg, "a").unlink()  # 쓸모없는 probe → 판정 끝, 새 probe
    assert check_access(cfg, T0 + timedelta(hours=1), home, uploaded=Rec(True)).state == "unusable"
    assert waits.peek(cfg, drive.PROBE_WAIT, sb_home=home) is None
    write_probe(cfg, T0 + timedelta(hours=1), home)
    check_access(cfg, T0 + timedelta(hours=1, minutes=1), home, uploaded=Rec(False))
    assert waits.peek(cfg, drive.PROBE_WAIT, sb_home=home).waited == 0


def test_sleep_gap_not_counted(env):
    """리뷰 3-5: 잠자기 틈은 기다린 시간에 넣지 않는다(관찰 사이 틈은 GAP까지만)."""
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=Rec(False))
    acc = check_access(cfg, T0 + timedelta(hours=10), home, uploaded=Rec(False))  # 밤새 잠잠
    assert acc.state == "pending"
    assert waits.peek(cfg, drive.PROBE_WAIT, sb_home=home).waited == waits.GAP


# ---- 리뷰 4-A 불변식: ok가 아닌 판정은 모두 끝이 있다 ----
# 즉시 판정을 끝내는 원인(unusable)과 기다리는 원인(pending) 모두, 5분마다 깨우면 DEADLINE + 10분 안에
# 새 probe가 써진다. 새 probe가 써지면 그것을 다시 판정할 수 있으므로 접근 판정이 영원히 멈추지 않는다.

def _broken(cfg, home, mp):
    probe_path(cfg, "a").write_text("{깨짐")


def _missing(cfg, home, mp):
    probe_path(cfg, "a").unlink()


def _ts_mismatch(cfg, home, mp):
    probe_path(cfg, "a").write_text(json.dumps({"ts": "2020-01-01T00:00:00+09:00"}))


def _read_oserror(cfg, home, mp):
    def boom(path):
        raise PermissionError("읽기 거부")
    mp.setattr(drive, "read_json", boom)


def _read_timeout(cfg, home, mp):
    mp.setattr(drive, "call_within", lambda fn, budget, name=None: (False, None))


CAUSES = {  # 원인 → (준비, isUploaded 값)
    "not-uploaded": (None, False),
    "not-cloud": (None, None),
    "broken": (_broken, True),
    "missing": (_missing, True),
    "ts-mismatch": (_ts_mismatch, True),
    "read-oserror": (_read_oserror, True),
    "read-timeout": (_read_timeout, True),
}


PENDING_CAUSES = {"not-uploaded", "not-cloud", "read-oserror", "read-timeout"}


@pytest.mark.parametrize("cause", sorted(CAUSES))
def test_every_non_ok_cause_ends(env, monkeypatch, cause):
    cfg, home = env
    prepare, value = CAUSES[cause]
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    first_b = probe_path(cfg, "b").read_text()
    if prepare:
        prepare(cfg, home, monkeypatch)
    limit = T0 + timedelta(minutes=5) + timedelta(seconds=waits.DEADLINE) + timedelta(minutes=10)
    now, replaced = T0 + timedelta(minutes=10), None
    states = set()
    while now <= limit:
        acc = check_access(cfg, now, home, uploaded=Rec(value))
        states.add(acc.state)
        assert acc.state != "ok"
        if write_probe(cfg, now, home) is not None:
            replaced = now
            break
        now += timedelta(minutes=5)
    assert replaced is not None, (cause, states)
    if cause in PENDING_CAUSES:  # 정말로 기다리는 원인은 기한까지 기다린 뒤에 버린다(너무 일찍 버리지 않음)
        assert states == {"pending", "unusable"} and replaced - T0 >= timedelta(seconds=waits.DEADLINE)
    else:
        assert states == {"unusable"} and replaced == T0 + timedelta(minutes=10)
    assert probe_path(cfg, "a").exists() and probe_path(cfg, "b").read_text() == first_b
    assert waits.peek(cfg, drive.PROBE_WAIT, sb_home=home) is None  # 판정을 끝내면 기다림 기록도 지운다


# ---- 리뷰 5-4 불변식: 로컬 기록(probe-judged, 기다림)을 쓰지 못해도 check_access는 판정을 돌려준다 ----

def _boom(*a, **kw):
    raise PermissionError("로컬 쓰기 거부")


@pytest.mark.parametrize("failing", ["observe", "clear", "local_set"])
@pytest.mark.parametrize("cause", sorted(CAUSES) + ["ok"])
def test_local_record_failure_keeps_decision(env, monkeypatch, cause, failing):
    cfg, home = env
    prepare, value = CAUSES.get(cause, (None, True))
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    expected = check_access(cfg, T0 + timedelta(minutes=10), home, uploaded=Rec(value), record=False).state \
        if prepare is None else None
    if prepare:
        prepare(cfg, home, monkeypatch)
    target = {"observe": (waits, "observe"), "clear": (waits, "clear"), "local_set": (drive, "local_set")}[failing]
    monkeypatch.setattr(*target, _boom)
    acc = check_access(cfg, T0 + timedelta(minutes=10), home, uploaded=Rec(value))
    if expected is not None:
        assert acc.state == expected
    touched = (failing == "observe" and acc.state == "pending") or (failing != "observe" and acc.state != "pending")
    assert ("로컬 기록 실패" in acc.reason) == touched, (cause, failing, acc)


@pytest.mark.parametrize("failing", ["local_set", "clear"])
def test_finish_writes_are_independent(env, monkeypatch, failing):
    """리뷰 6-7: 판정을 끝낼 때 probe-judged와 기다림 지우기는 따로 한다. 하나가 실패해도 다른 하나는 된다."""
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=Rec(False))  # 기다림 기록이 생김
    target = (drive, "local_set") if failing == "local_set" else (waits, "clear")
    monkeypatch.setattr(*target, _boom)
    acc = check_access(cfg, T0 + timedelta(minutes=10), home, uploaded=Rec(True))
    assert acc.state == "ok" and "로컬 기록 실패" in acc.reason
    if failing == "local_set":
        assert waits.peek(cfg, drive.PROBE_WAIT, sb_home=home) is None  # 지우기는 됐다
    else:
        assert local_get(cfg, "probe-judged", home) is not None  # probe-judged는 써졌다
