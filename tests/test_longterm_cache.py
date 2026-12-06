"""D83: 장기기억 항상 넣기 — 로컬 사본, 읽기 시간 예산, dataless 처리."""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

import pytest

import sb.session_start as ss
from conftest import write_cfg
from sb.config import Config
from sb.session_start import SB_GUIDE, build_context

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "brain").mkdir()
    return Config("personal", "macbook-air", tmp_path / "brain", None)


@pytest.fixture
def repo_cwd(tmp_path):
    repo = tmp_path / "second-brain"
    (repo / ".git").mkdir(parents=True)
    return repo


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def cache_index(sb_home):
    return sb_home / "cache" / "personal" / "important-index.md"


def cache_project(sb_home, name="second-brain"):
    return sb_home / "cache" / "personal" / "projects" / f"{name}.md"


def set_mtime(path, stamp="2026-12-01 09:30"):
    t = datetime.strptime(stamp, "%Y-%m-%d %H:%M").timestamp()
    os.utime(path, (t, t))


MARK = "(로컬 사본: 2026-12-01 09:30 기준. 원본을 읽지 못함)"


# --- 사본 만들기 ---

def test_successful_read_writes_cache(cfg, repo_cwd, _isolated_sb_home):
    write(cfg.brain_root / "important" / "index.md", "- 패턴 A\n")
    write(cfg.brain_root / "projects" / "second-brain.md", "## 현재 상태\n- 할 일\n")
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert "- 패턴 A" in ctx and "로컬 사본" not in ctx and warns == []
    assert cache_index(_isolated_sb_home).read_text(encoding="utf-8") == "- 패턴 A\n"
    assert cache_project(_isolated_sb_home).read_text(encoding="utf-8") == "## 현재 상태\n- 할 일\n"


def test_missing_original_keeps_cache_and_does_not_use_it(cfg, repo_cwd, _isolated_sb_home):
    write(cache_index(_isolated_sb_home), "- 옛 사본\n")
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert ctx == SB_GUIDE and warns == []
    assert cache_index(_isolated_sb_home).read_text(encoding="utf-8") == "- 옛 사본\n"


def test_cache_write_failure_is_only_logged(cfg, repo_cwd, _isolated_sb_home, monkeypatch):
    write(cfg.brain_root / "important" / "index.md", "- 패턴 A\n")
    errors = []

    def boom(path, text):
        raise OSError("read-only")
    monkeypatch.setattr(ss, "atomic_write_text", boom)
    ctx, warns = build_context(cfg, repo_cwd, False, on_error=errors.append)
    assert "- 패턴 A" in ctx and warns == [] and len(errors) == 1


# --- 원본을 못 읽으면 사본 ---

def test_read_error_uses_cache_with_mark(cfg, repo_cwd, _isolated_sb_home, monkeypatch):
    write(cfg.brain_root / "important" / "index.md", "- 새것\n")
    write(cache_index(_isolated_sb_home), "- 사본 패턴\n")
    set_mtime(cache_index(_isolated_sb_home))

    def boom(path):
        raise OSError(11, "Resource deadlock avoided")
    monkeypatch.setattr(ss, "_read_text", boom)
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert f"## 장기기억\n{MARK}\n- 사본 패턴" in ctx
    assert warns == ["Second Brain: 장기기억 원본을 읽지 못해(OSError) 로컬 사본(2026-12-01 09:30 기준)을 넣음"]


def test_dataless_is_not_read_and_uses_cache(cfg, repo_cwd, _isolated_sb_home, monkeypatch):
    index = write(cfg.brain_root / "important" / "index.md", "- 새것\n") or cfg.brain_root / "important" / "index.md"
    write(cache_index(_isolated_sb_home), "- 사본 패턴\n")
    set_mtime(cache_index(_isolated_sb_home))
    real_stat = os.stat

    class St:
        def __init__(self, st):
            self.st_flags = ss.SF_DATALESS
            self.st_mtime = st.st_mtime

    monkeypatch.setattr(ss, "_stat", lambda p: St(real_stat(p)) if Path(p) == index else real_stat(p))
    read_called = []
    monkeypatch.setattr(ss, "_read_text", lambda p: read_called.append(p) or "x")
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert index not in read_called
    assert MARK in ctx and "- 사본 패턴" in ctx and "- 새것" not in ctx
    assert "아직 내려받지 않음" in warns[0]


def test_timeout_uses_cache(cfg, repo_cwd, _isolated_sb_home, monkeypatch):
    write(cfg.brain_root / "important" / "index.md", "- 새것\n")
    write(cache_index(_isolated_sb_home), "- 사본 패턴\n")
    set_mtime(cache_index(_isolated_sb_home))
    monkeypatch.setattr(ss, "_read_text", lambda p: time.sleep(5))
    started = time.monotonic()
    ctx, warns = build_context(cfg, repo_cwd, False, budget=0.3)
    assert time.monotonic() - started < 2
    assert MARK in ctx and "시간 초과" in warns[0]
    assert ss.reads_pending() is True


def test_no_cache_and_error_only_warns(cfg, repo_cwd, monkeypatch):
    write(cfg.brain_root / "important" / "index.md", "x\n")
    monkeypatch.setattr(ss, "_read_text", lambda p: (_ for _ in ()).throw(OSError("x")))
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert ctx == SB_GUIDE and warns == ["Second Brain: 장기기억을 읽지 못해 건너뜀 (OSError)"]


def test_project_state_from_cache(cfg, repo_cwd, _isolated_sb_home, monkeypatch):
    write(cfg.brain_root / "projects" / "second-brain.md", "## 현재 상태\n- 새 할 일\n")
    write(cache_project(_isolated_sb_home), "## 현재 상태\n- 사본 할 일\n\n## 일지\n- x\n")
    set_mtime(cache_project(_isolated_sb_home))
    monkeypatch.setattr(ss, "_read_text", lambda p: (_ for _ in ()).throw(PermissionError("x")))
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert f"## 작업 일지 현재 상태 (second-brain)\n{MARK}\n- 사본 할 일" in ctx and "## 일지" not in ctx
    assert any("작업 일지 원본을 읽지 못해(PermissionError)" in w for w in warns)


def test_brain_missing_uses_cache(tmp_path, repo_cwd, _isolated_sb_home):
    cfg = Config("personal", "macbook-air", tmp_path / "gone", None)
    write(cache_index(_isolated_sb_home), "- 사본 패턴\n")
    set_mtime(cache_index(_isolated_sb_home))
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert MARK in ctx and "- 사본 패턴" in ctx
    assert any("수집·사용 기록을 건너뜀" in w for w in warns)
    assert any("로컬 사본(2026-12-01 09:30 기준)" in w for w in warns)


def test_cache_respects_limit(cfg, repo_cwd, _isolated_sb_home, monkeypatch):
    write(cfg.brain_root / "important" / "index.md", "x\n")
    write(cache_index(_isolated_sb_home), "".join(f"- {i}번 사본 패턴 설명 문장\n" for i in range(2000)))
    monkeypatch.setattr(ss, "_read_text", lambda p: (_ for _ in ()).throw(OSError("x")))
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert len(ctx) <= ss.CONTEXT_LIMIT and MARK.split(":")[0] in ctx and "…(잘림)" in ctx


def test_purpose_separates_cache(tmp_path, repo_cwd, _isolated_sb_home):
    (tmp_path / "w").mkdir()
    cfg = Config("work", "macbook-pro", tmp_path / "w", None)
    write(cfg.brain_root / "important" / "index.md", "- 회사\n")
    build_context(cfg, repo_cwd, False)
    assert (_isolated_sb_home / "cache" / "work" / "important-index.md").exists()
    assert not cache_index(_isolated_sb_home).exists()


# --- 막혀도 hook은 곧바로 끝난다 (실제 진입점) ---

def test_hook_exits_fast_when_read_blocks_forever(tmp_path):
    home = tmp_path / "home"
    brain = tmp_path / "brain"
    (brain / "important").mkdir(parents=True)
    os.mkfifo(str(brain / "important" / "index.md"))  # 읽으면 쓰는 쪽이 올 때까지 영원히 막힌다
    cache = home / ".second-brain" / "cache" / "personal" / "important-index.md"
    write(cache, "- 막혀도 들어가는 사본\n")
    cfg_path = write_cfg(tmp_path, brain_root=str(brain))
    payload = json.dumps({"session_id": "s-1", "cwd": str(tmp_path), "source": "startup",
                          "hook_event_name": "SessionStart"})
    started = time.monotonic()
    r = subprocess.run([str(REPO / "bin" / "sb"), "hook", "session-start"], input=payload,
                       capture_output=True, text=True, timeout=10,
                       env={"HOME": str(home), "SB_CONFIG": str(cfg_path), "PATH": os.environ["PATH"]})
    elapsed = time.monotonic() - started
    assert elapsed < 4, elapsed
    assert r.returncode == 0
    out = json.loads(r.stdout)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert ctx.startswith(SB_GUIDE) and "- 막혀도 들어가는 사본" in ctx and "(로컬 사본:" in ctx
    assert "시간 초과" in out["systemMessage"]


# --- D84: 원본이 내려받아지지 않았으면 Keep Downloaded 설정을 경고한다 ---

def _dataless(monkeypatch, target):
    real_stat = os.stat

    class St:
        st_flags = ss.SF_DATALESS

    monkeypatch.setattr(ss, "_stat", lambda p: St() if Path(p) == target else real_stat(p))


def test_dataless_warns_keep_downloaded(cfg, repo_cwd, monkeypatch):
    index = cfg.brain_root / "important" / "index.md"
    write(index, "x\n")
    _dataless(monkeypatch, index)
    _, warns = build_context(cfg, repo_cwd, False)
    keep = [w for w in warns if "Keep Downloaded" in w]
    assert len(keep) == 1 and str(cfg.brain_root) in keep[0]


def test_keep_downloaded_warned_once_for_two_dataless(cfg, repo_cwd, monkeypatch):
    index = cfg.brain_root / "important" / "index.md"
    write(index, "x\n")
    proj = cfg.brain_root / "projects" / f"{repo_cwd.name}.md"
    write(proj, "## 현재 상태\n- y\n")
    real_stat = os.stat

    class St:
        st_flags = ss.SF_DATALESS

    monkeypatch.setattr(ss, "_stat", lambda p: St() if Path(p) in (index, proj) else real_stat(p))
    _, warns = build_context(cfg, repo_cwd, False)
    assert sum("Keep Downloaded" in w for w in warns) == 1


def test_timeout_and_error_do_not_warn_keep_downloaded(cfg, repo_cwd, monkeypatch):
    write(cfg.brain_root / "important" / "index.md", "x\n")
    monkeypatch.setattr(ss, "_read_text", lambda p: time.sleep(5))
    _, warns = build_context(cfg, repo_cwd, False, budget=0.2)
    assert not any("Keep Downloaded" in w for w in warns)
    monkeypatch.setattr(ss, "_read_text", lambda p: (_ for _ in ()).throw(OSError("x")))
    _, warns = build_context(cfg, repo_cwd, False)
    assert not any("Keep Downloaded" in w for w in warns)


def test_no_prefetch_module():
    import importlib.util
    assert importlib.util.find_spec("sb.prefetch") is None
