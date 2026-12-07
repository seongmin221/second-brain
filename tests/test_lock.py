from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from sb.config import Config
from sb.lock import ROUTINE_TTL, LockBusy, LockLost, acquire, held

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=KST)


def _cfg(tmp_path):
    return Config("personal", "mac-mini-seongmin", tmp_path / "brain", None)


def _no_sleep(_):
    pass


def _lock_path(tmp_path):
    return tmp_path / "brain" / "state" / "lock"


def _write_other(tmp_path, expires_at, token="other"):
    p = _lock_path(tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"v": 1, "token": token, "holder": "bot", "device": "macbook-air", "pid": 1,
                             "acquired_at": NOW.isoformat(), "expires_at": expires_at.isoformat()}))


def test_acquire_and_release(tmp_path):
    lock = acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, pid=42, sleep=_no_sleep)
    data = json.loads(_lock_path(tmp_path).read_text())
    assert data["token"] == lock.token and data["holder"] == "routine" and data["pid"] == 42
    assert data["device"] == "mac-mini-seongmin" and data["v"] == 1
    assert lock.expires_at == NOW + timedelta(seconds=ROUTINE_TTL) and lock.took_over is None
    lock.release()
    assert not _lock_path(tmp_path).exists()


def test_busy_when_other_holds(tmp_path):
    _write_other(tmp_path, NOW + timedelta(minutes=5))
    before = _lock_path(tmp_path).read_text()
    with pytest.raises(LockBusy) as ei:
        acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=_no_sleep)
    assert ei.value.info["device"] == "macbook-air"
    assert _lock_path(tmp_path).read_text() == before


def test_take_over_expired(tmp_path):
    _write_other(tmp_path, NOW - timedelta(seconds=1), token="old")
    lock = acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=_no_sleep)
    assert lock.took_over["token"] == "old"
    assert json.loads(_lock_path(tmp_path).read_text())["token"] == lock.token


def test_broken_lock_file_taken(tmp_path):
    p = _lock_path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text("{")
    lock = acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=_no_sleep)
    assert json.loads(p.read_text())["token"] == lock.token


def test_lost_race_after_settle(tmp_path):
    def racer(_):
        _write_other(tmp_path, NOW + timedelta(minutes=5), token="winner")

    with pytest.raises(LockBusy) as ei:
        acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=racer)
    assert ei.value.info["token"] == "winner"
    assert json.loads(_lock_path(tmp_path).read_text())["token"] == "winner"


def test_release_keeps_others(tmp_path):
    lock = acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=_no_sleep)
    _write_other(tmp_path, NOW + timedelta(hours=1), token="thief")
    lock.release()
    assert json.loads(_lock_path(tmp_path).read_text())["token"] == "thief"


def test_refresh_extends(tmp_path):
    lock = acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=_no_sleep)
    later = NOW + timedelta(minutes=10)
    lock.refresh(later)
    expected = later + timedelta(seconds=ROUTINE_TTL)
    assert lock.expires_at == expected
    assert datetime.fromisoformat(json.loads(_lock_path(tmp_path).read_text())["expires_at"]) == expected


def test_refresh_lost(tmp_path):
    lock = acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=_no_sleep)
    _write_other(tmp_path, NOW + timedelta(hours=1), token="thief")
    with pytest.raises(LockLost):
        lock.refresh(NOW + timedelta(minutes=1))
    _lock_path(tmp_path).unlink()
    with pytest.raises(LockLost):
        lock.refresh(NOW + timedelta(minutes=1))


def test_held_releases_on_exception(tmp_path):
    with pytest.raises(RuntimeError):
        with held(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=_no_sleep) as lock:
            assert lock.holder == "routine" and _lock_path(tmp_path).exists()
            raise RuntimeError("boom")
    assert not _lock_path(tmp_path).exists()
