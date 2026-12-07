"""D85: Claude Code가 띄운 프로세스도 brain의 dataless 파일을 내려받는다.

Claude Code가 띄운 프로세스는 dataless 파일 내려받기 정책이 꺼진 채 시작한다(EDEADLK). sb는 시작할 때
자기 프로세스의 정책을 켜고, Read 도구·rg가 brain 파일을 열기 전에 hook·sb roots가 미리 내려받는다.
"""
from __future__ import annotations

import errno
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import sb.fetch as fetch
import sb.fsio as fsio
import sb.session_start as ss
from conftest import write_cfg
from sb.config import Config
from sb.hooks import run_hook

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=timezone(timedelta(hours=9)))


class FakeLibc:
    def __init__(self, ret=0):
        self.calls = []
        self.ret = ret

    def setiopolicy_np(self, *args):
        self.calls.append(args)
        return self.ret


# --- 프로세스 정책 켜기 ---

def test_allow_dataless_download_sets_process_policy_on(monkeypatch):
    monkeypatch.setattr(fsio.sys, "platform", "darwin")
    libc = FakeLibc()
    assert fsio.allow_dataless_download(libc) is True
    assert libc.calls == [(3, 0, 2)]


def test_allow_dataless_download_failure_is_false(monkeypatch):
    monkeypatch.setattr(fsio.sys, "platform", "darwin")
    assert fsio.allow_dataless_download(FakeLibc(ret=-1)) is False


def test_allow_dataless_download_not_darwin(monkeypatch):
    monkeypatch.setattr(fsio.sys, "platform", "linux")
    libc = FakeLibc()
    assert fsio.allow_dataless_download(libc) is False and libc.calls == []


def test_cli_main_allows_download_first(monkeypatch):
    import sb.cli as cli
    called = []
    monkeypatch.setattr(fsio, "allow_dataless_download", lambda *a: called.append(True) or True)
    cli.main([])
    assert called == [True]


# --- 파일 내려받기 ---

def _mark_dataless(monkeypatch, targets):
    real_stat = os.stat
    targets = {Path(t) for t in targets}

    class St:
        st_flags = ss.SF_DATALESS

    monkeypatch.setattr(ss, "_stat", lambda p: St() if Path(p) in targets else real_stat(p))


def _record_materialize(monkeypatch):
    opened = []
    monkeypatch.setattr(fetch, "_materialize", lambda p: opened.append(Path(p)))
    return opened


def test_fetch_file_reads_only_dataless(tmp_path, monkeypatch):
    local = tmp_path / "a.md"
    cloud = tmp_path / "b.md"
    local.write_text("a", encoding="utf-8")
    cloud.write_text("b", encoding="utf-8")
    _mark_dataless(monkeypatch, [cloud])
    opened = _record_materialize(monkeypatch)
    assert fetch.fetch_file(local, 1.0) == fetch.LOCAL
    assert fetch.fetch_file(cloud, 1.0) == fetch.FETCHED
    assert fetch.fetch_file(tmp_path / "none.md", 1.0) == fetch.MISSING
    assert opened == [cloud]


def test_fetch_file_timeout_returns_fast(tmp_path, monkeypatch):
    cloud = tmp_path / "b.md"
    cloud.write_text("b", encoding="utf-8")
    _mark_dataless(monkeypatch, [cloud])
    monkeypatch.setattr(fetch, "_materialize", lambda p: time.sleep(5))
    started = time.monotonic()
    assert fetch.fetch_file(cloud, 0.2) == fetch.TIMEOUT
    assert time.monotonic() - started < 2
    assert ss.reads_pending() is True  # hook은 이것을 보고 os._exit로 끝낸다


def test_fetch_file_deadlock_is_blocked(tmp_path, monkeypatch):
    cloud = tmp_path / "b.md"
    cloud.write_text("b", encoding="utf-8")
    _mark_dataless(monkeypatch, [cloud])
    monkeypatch.setattr(fetch, "_materialize",
                        lambda p: (_ for _ in ()).throw(OSError(errno.EDEADLK, "Resource deadlock avoided")))
    assert fetch.fetch_file(cloud, 1.0) == fetch.BLOCKED



def test_fetch_file_non_oserror_is_error(tmp_path):
    """PR #1 2차 리뷰: 경로의 NUL은 realpath·stat에서 ValueError를 낸다. KeyError로 원인을 덮지 않고 ERROR로 끝난다."""
    bad = Path(str(tmp_path / "a") + "\x00b.md")
    assert fetch.fetch_file(bad, 1.0) == fetch.ERROR
    assert fetch.fetch_file(bad, 1.0, root=tmp_path) == fetch.ERROR

def test_fetch_tree_fetches_dataless_md_under_roots(tmp_path, monkeypatch):
    base = tmp_path / "base"
    (base / "sub").mkdir(parents=True)
    a, b, c = base / "a.md", base / "sub" / "b.md", base / "c.txt"
    for p in (a, b, c):
        p.write_text("x", encoding="utf-8")
    _mark_dataless(monkeypatch, [b, c])
    opened = _record_materialize(monkeypatch)
    fetched, failed, finished = fetch.fetch_tree([base, tmp_path / "gone"], 1.0)
    assert (fetched, failed, finished) == (1, 0, True)
    assert opened == [b]


# --- PreToolUse(Read) hook ---

@pytest.fixture
def brain_env(tmp_path):
    brain = tmp_path / "brain"
    (brain / "important").mkdir(parents=True)
    note = brain / "important" / "n.md"
    note.write_text("x", encoding="utf-8")
    return brain, note, write_cfg(tmp_path, brain_root=str(brain)), tmp_path / "logs"


def _pre_read(path, cfg_path, log_dir, env=None):
    payload = json.dumps({"session_id": "s-1", "cwd": "/tmp", "hook_event_name": "PreToolUse",
                          "tool_name": "Read", "tool_input": {"file_path": str(path)}})
    return run_hook("pre-tool-use", payload, env or {}, NOW, cfg_path, log_dir)


def test_pre_read_fetches_brain_file(brain_env, monkeypatch):
    brain, note, cfg_path, log_dir = brain_env
    _mark_dataless(monkeypatch, [note])
    opened = _record_materialize(monkeypatch)
    assert _pre_read(note, cfg_path, log_dir) == ""
    assert opened == [note]


def test_pre_read_ignores_files_outside_brain(brain_env, tmp_path, monkeypatch):
    _, _, cfg_path, log_dir = brain_env
    other = tmp_path / "other.md"
    other.write_text("x", encoding="utf-8")
    _mark_dataless(monkeypatch, [other])
    opened = _record_materialize(monkeypatch)
    assert _pre_read(other, cfg_path, log_dir) == ""
    assert opened == []


def test_pre_read_runs_even_when_collection_off(brain_env, monkeypatch):
    """내려받기는 기록이 아니다. 루틴(SB_DISABLE_HOOKS=1)이 노트를 읽을 때도 필요하다."""
    brain, note, cfg_path, log_dir = brain_env
    _mark_dataless(monkeypatch, [note])
    opened = _record_materialize(monkeypatch)
    _pre_read(note, cfg_path, log_dir, env={"SB_DISABLE_HOOKS": "1"})
    assert opened == [note]


def test_pre_read_other_tools_ignored(brain_env, monkeypatch):
    brain, note, cfg_path, log_dir = brain_env
    _mark_dataless(monkeypatch, [note])
    opened = _record_materialize(monkeypatch)
    payload = json.dumps({"tool_name": "Edit", "tool_input": {"file_path": str(note)}})
    assert run_hook("pre-tool-use", payload, {}, NOW, cfg_path, log_dir) == ""
    assert opened == []


def test_pre_read_bad_input_logs_and_passes(brain_env):
    _, _, cfg_path, log_dir = brain_env
    assert run_hook("pre-tool-use", "not json", {}, NOW, cfg_path, log_dir) == ""
    assert "pre-tool-use" in (log_dir / "hook-errors.log").read_text(encoding="utf-8")


# --- sb roots ---

def test_roots_fetches_and_warns_when_unfinished(brain_env, monkeypatch, capsys):
    import sb.cli as cli
    brain, note, cfg_path, _ = brain_env
    monkeypatch.setenv("SB_CONFIG", str(cfg_path))
    monkeypatch.setattr(fetch, "fetch_tree", lambda roots, budget: (0, 1, True))
    assert cli._roots([]) == 0
    out = capsys.readouterr()
    assert out.out.startswith(f"# brain: {brain} (personal)")
    assert "1개" in out.err and "내려받지 못함" in out.err


def test_roots_quiet_when_all_fetched(brain_env, monkeypatch, capsys):
    import sb.cli as cli
    _, _, cfg_path, _ = brain_env
    monkeypatch.setenv("SB_CONFIG", str(cfg_path))
    monkeypatch.setattr(fetch, "fetch_tree", lambda roots, budget: (3, 0, True))
    assert cli._roots([]) == 0
    assert capsys.readouterr().err == ""


# --- SessionStart: dataless 원본도 읽는다 ---

def test_session_start_reads_dataless_source(tmp_path, monkeypatch):
    (tmp_path / "brain" / "important").mkdir(parents=True)
    cfg = Config("work", "macbook-pro", tmp_path / "brain", None)
    index = cfg.brain_root / "important" / "index.md"
    index.write_text("- 새것\n", encoding="utf-8")
    _mark_dataless(monkeypatch, [index])
    ctx, warns = ss.build_context(cfg, None, False)
    assert "- 새것" in ctx and warns == []


# --- PR #1 리뷰: brain_root를 심볼릭 링크·다른 대소문자로 적어도 Read 전에 내려받는다 ---

@pytest.fixture
def linked_brain(tmp_path):
    real = tmp_path / "real-brain"
    (real / "important").mkdir(parents=True)
    note = real / "important" / "n.md"
    note.write_text("x", encoding="utf-8")
    link = tmp_path / "brain-link"
    link.symlink_to(real, target_is_directory=True)
    return real, link, note, tmp_path / "logs"


def test_pre_read_real_path_when_root_is_symlink(linked_brain, tmp_path, monkeypatch):
    real, link, note, log_dir = linked_brain
    cfg_path = write_cfg(tmp_path, brain_root=str(link))
    _mark_dataless(monkeypatch, [note])
    opened = _record_materialize(monkeypatch)
    assert _pre_read(note, cfg_path, log_dir) == ""
    assert opened == [note]


def test_pre_read_symlink_path_when_root_is_real(linked_brain, tmp_path, monkeypatch):
    real, link, note, log_dir = linked_brain
    cfg_path = write_cfg(tmp_path, brain_root=str(real))
    via_link = link / "important" / "n.md"
    _mark_dataless(monkeypatch, [via_link])
    opened = _record_materialize(monkeypatch)
    assert _pre_read(via_link, cfg_path, log_dir) == ""
    assert opened == [via_link]


def test_is_under_resolves_symlink(linked_brain):
    real, link, note, _ = linked_brain
    assert fetch.is_under(note, link) and fetch.is_under(link / "important" / "n.md", real)
    assert not fetch.is_under(real.parent / "other.md", link)


def test_is_under_case_insensitive_on_darwin(tmp_path, monkeypatch):
    root = tmp_path / "Brain"
    monkeypatch.setattr(fetch.sys, "platform", "darwin")
    assert fetch.is_under(tmp_path / "brain" / "n.md", root)
    monkeypatch.setattr(fetch.sys, "platform", "linux")
    assert not fetch.is_under(tmp_path / "brain" / "n.md", root)


def test_pre_read_stalled_path_check_returns_fast(brain_env, monkeypatch):
    """경로 비교의 realpath도 멈춘 마운트에서 막힐 수 있어 내려받기 스레드 안에서 한다."""
    brain, note, cfg_path, log_dir = brain_env
    monkeypatch.setattr(ss, "_workers", [])
    monkeypatch.setattr(fetch, "FETCH_BUDGET", 0.1)
    monkeypatch.setattr(fetch, "is_under", lambda p, r: time.sleep(1.0) or True)
    start = time.monotonic()
    assert _pre_read(note, cfg_path, log_dir) == ""
    assert time.monotonic() - start < 0.8
