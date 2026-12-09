from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from sb.config import Config
from sb.drive import check_access, is_uploaded, probe_path, write_probe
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


def test_pending_since_set_once(env):
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    assert local_get(cfg, "probe-pending-since", home) == T0.isoformat()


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
    assert local_get(cfg, "probe-pending-since", home) is None


def test_check_not_uploaded(env):
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(minutes=5), home)
    acc = check_access(cfg, T0 + timedelta(minutes=6), home, uploaded=Rec(False))
    assert not acc.ok and "업로드되지 않음" in acc.reason and acc.stuck is False
    assert local_get(cfg, "probe-pending-since", home) == T0.isoformat()


def test_check_stuck_after_3h(env):
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(hours=3), home)
    acc = check_access(cfg, T0 + timedelta(hours=3, minutes=1), home, uploaded=Rec(False))
    assert not acc.ok and acc.stuck is True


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


def test_check_not_cloud_reason(env):
    """리뷰 1-5: isUploaded가 None이면 원인(클라우드 파일이 아님)을 말한다. ok로 바꾸지 않는다."""
    cfg, home = env
    write_probe(cfg, T0, home)
    write_probe(cfg, T0 + timedelta(hours=3, minutes=1), home)
    acc = check_access(cfg, T0 + timedelta(hours=3, minutes=2), home, uploaded=Rec(None))
    assert not acc.ok and acc.not_cloud and acc.stuck
    assert acc.reason == "클라우드 파일이 아님(업로드 상태를 읽을 수 없음)"
    acc = check_access(cfg, T0 + timedelta(hours=3, minutes=2), home, uploaded=Rec(False))
    assert not acc.not_cloud
