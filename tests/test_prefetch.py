"""D83 §3 (결정 B): 내려받지 않은 iCloud 원본을 떼어 낸 프로세스가 한 번 읽어 내려받게 한다."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import sb.prefetch as pf


class FakePopen:
    calls = []

    def __init__(self, args, **kw):
        FakePopen.calls.append((args, kw))
        self.pid = os.getpid()  # 살아 있는 pid


@pytest.fixture
def icloud(tmp_path, monkeypatch):
    root = tmp_path / "Library" / "Mobile Documents"
    root.mkdir(parents=True)
    monkeypatch.setattr(pf, "ICLOUD_ROOT", root)
    FakePopen.calls = []
    return root


def locks(sb_home):
    d = sb_home / "cache" / "prefetch"
    return sorted(d.glob("*.lock")) if d.exists() else []


def test_outside_icloud_skipped(tmp_path, icloud):
    assert pf.request_download(tmp_path / "works" / "index.md", tmp_path / "sb", popen=FakePopen) is False
    assert FakePopen.calls == [] and locks(tmp_path / "sb") == []


def test_spawns_detached_reader(tmp_path, icloud):
    target = icloud / "second-brain" / "important" / "index.md"
    assert pf.request_download(target, tmp_path / "sb", popen=FakePopen) is True
    (args, kw), = FakePopen.calls
    assert args[0] == sys.executable and args[1].endswith("prefetch.py")
    assert args[2] == str(target) and float(args[4]) == pf.MAX_SECONDS == 600
    assert kw["start_new_session"] is True
    assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
    lock, = locks(tmp_path / "sb")
    assert args[3] == str(lock) and lock.read_text() == str(os.getpid())


def test_no_second_reader_while_running(tmp_path, icloud):
    target = icloud / "a.md"
    assert pf.request_download(target, tmp_path / "sb", popen=FakePopen) is True
    assert pf.request_download(target, tmp_path / "sb", popen=FakePopen) is False
    assert len(FakePopen.calls) == 1


def test_other_file_gets_own_reader(tmp_path, icloud):
    pf.request_download(icloud / "a.md", tmp_path / "sb", popen=FakePopen)
    assert pf.request_download(icloud / "b.md", tmp_path / "sb", popen=FakePopen) is True


def test_stale_lock_dead_pid_replaced(tmp_path, icloud):
    target = icloud / "a.md"
    pf.request_download(target, tmp_path / "sb", popen=FakePopen)
    lock, = locks(tmp_path / "sb")
    lock.write_text("999999")  # 없는 pid
    assert pf.request_download(target, tmp_path / "sb", popen=FakePopen) is True


def test_stale_lock_too_old_replaced(tmp_path, icloud):
    target = icloud / "a.md"
    pf.request_download(target, tmp_path / "sb", popen=FakePopen)
    lock, = locks(tmp_path / "sb")
    old = time.time() - pf.MAX_SECONDS - 120
    os.utime(lock, (old, old))
    assert pf.request_download(target, tmp_path / "sb", popen=FakePopen) is True


def test_spawn_failure_removes_lock(tmp_path, icloud):
    def boom(*a, **k):
        raise OSError("no exec")
    assert pf.request_download(icloud / "a.md", tmp_path / "sb", popen=boom) is False
    assert locks(tmp_path / "sb") == []


def run_child(target, lock, max_seconds):
    script = Path(pf.__file__)
    return subprocess.run([sys.executable, str(script), str(target), str(lock), str(max_seconds)],
                          capture_output=True, text=True, timeout=15)


def test_child_reads_and_removes_lock(tmp_path):
    target = tmp_path / "index.md"
    target.write_text("내용", encoding="utf-8")
    lock = tmp_path / "x.lock"
    lock.write_text("")
    r = run_child(target, lock, 5)
    assert r.returncode == 0 and not lock.exists()


def test_child_stops_at_time_limit(tmp_path):
    target = tmp_path / "fifo"
    os.mkfifo(str(target))  # 읽으면 영원히 막힌다
    lock = tmp_path / "x.lock"
    lock.write_text("")
    started = time.monotonic()
    r = run_child(target, lock, 0.5)
    assert time.monotonic() - started < 5
    assert r.returncode == 0 and not lock.exists()


def test_child_missing_file_removes_lock(tmp_path):
    lock = tmp_path / "x.lock"
    lock.write_text("")
    assert run_child(tmp_path / "none.md", lock, 5).returncode == 0 and not lock.exists()
