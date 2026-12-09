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



def test_same_device_flock_excludes(tmp_path):
    """리뷰 3-6: 같은 기기 안의 배타는 로컬 flock으로 한다. 못 잡으면 클라우드 lock을 건드리지 않고 LockBusy."""
    first = acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=_no_sleep)
    before = _lock_path(tmp_path).read_text()
    with pytest.raises(LockBusy) as e:
        acquire(_cfg(tmp_path), "bot", 300, NOW, sleep=_no_sleep)
    assert "같은 기기" in str(e.value) and _lock_path(tmp_path).read_text() == before
    first.release()
    acquire(_cfg(tmp_path), "bot", 300, NOW, sleep=_no_sleep).release()


def test_same_device_dead_holder_taken_over(tmp_path):
    """flock을 잡았는데 클라우드 lock이 이 기기 것이면 그 프로세스는 죽은 것이다. 만료 전이어도 넘겨받는다."""
    p = _lock_path(tmp_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"v": 1, "token": "dead", "holder": "routine", "device": "mac-mini-seongmin", "pid": 1,
                             "acquired_at": NOW.isoformat(),
                             "expires_at": (NOW + timedelta(minutes=20)).isoformat()}))
    lock = acquire(_cfg(tmp_path), "routine", ROUTINE_TTL, NOW, sleep=_no_sleep)
    assert lock.took_over["token"] == "dead"
    lock.release()


def test_local_lock_closes_fd_once_across_threads(tmp_path, monkeypatch):
    """리뷰 5-3: 여러 스레드가 함께 close해도 fd는 한 번만 닫는다."""
    import os
    import threading

    import sb.lock as lock_mod
    for _ in range(50):
        guard = lock_mod.local_lock("personal", tmp_path)
        fd = guard._fd
        closes = []
        real_close = os.close

        def counting(n, fd=fd):
            if n == fd:
                closes.append(n)
            real_close(n)
        monkeypatch.setattr(lock_mod.os, "close", counting)
        barrier = threading.Barrier(8)

        def go():
            barrier.wait()
            guard.close()
        threads = [threading.Thread(target=go) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        monkeypatch.setattr(lock_mod.os, "close", real_close)
        assert closes == [fd]
        lock_mod.local_lock("personal", tmp_path).close()  # 풀렸다
