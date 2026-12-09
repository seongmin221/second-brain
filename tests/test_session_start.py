from __future__ import annotations

import errno

import pytest

from sb.config import Config
import sb.session_start as ss
from sb.session_start import CONTEXT_LIMIT, SB_GUIDE, build_context, current_state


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


def test_guide_text_exact():
    assert SB_GUIDE.startswith("## Second Brain\n- 결정 순간에 `sb-note <kind> \"<한 줄>\"`을")
    for kind in ("decision", "rejection", "reversal", "scope", "mark", "end"):
        assert f"  - {kind}:" in SB_GUIDE
    assert SB_GUIDE.endswith("second-brain 스킬로 찾는다.")


def test_guide_index_and_state(cfg, repo_cwd):
    write(cfg.brain_root / "important" / "index.md", "- 패턴 A → 적용할 때\n")
    write(cfg.brain_root / "projects" / "second-brain.md",
          "# second-brain\n## 현재 상태\n- 계획 작성\n\n## 일지\n### 2026-12-05\n- 했다\n")
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert ctx.startswith(SB_GUIDE) and "- 패턴 A → 적용할 때" in ctx
    assert "## 작업 일지 현재 상태 (second-brain)\n- 계획 작성" in ctx and "## 일지" not in ctx
    assert warns == []


def test_current_state_missing_section(tmp_path):
    write(tmp_path / "p.md", "# p\n## 일지\n- x\n")
    assert current_state(tmp_path / "p.md") is None


def test_missing_index_silent(cfg, repo_cwd):
    assert build_context(cfg, repo_cwd, False) == (SB_GUIDE, [])


def test_unreadable_index_warns(cfg, repo_cwd, monkeypatch):
    write(cfg.brain_root / "important" / "index.md", "x\n")

    def boom(path):
        raise OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr(ss, "_read_text", boom)
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert ctx == SB_GUIDE
    assert warns == ["Second Brain: 장기기억을 읽지 못해 건너뜀 (OSError)"]


def test_no_config_guide_only(repo_cwd):
    ctx, warns = build_context(None, repo_cwd, False)
    assert ctx == SB_GUIDE and warns == ["Second Brain: 설정 파일(~/.second-brain/config.json)이 없음"]


def test_brain_missing_warns(tmp_path, repo_cwd):
    cfg = Config("work", "macbook-pro", tmp_path / "works-gone", None)
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert ctx == SB_GUIDE
    assert warns == [f"Second Brain: 저장소({tmp_path / 'works-gone'})가 없어 이 세션은 수집·사용 기록을 건너뜀"]


def test_collection_off_adds_line(cfg, repo_cwd):
    ctx, _ = build_context(cfg, repo_cwd, True)
    assert ctx == SB_GUIDE + "\n- 이 세션은 수집이 꺼져 있다. sb-note를 실행하지 않는다."


def test_trims_to_limit(cfg, repo_cwd):
    index = "".join(f"- {i}번 패턴: 단순하게 시작하고 문제가 생기면 조정한다 → 설계를 고를 때 적용\n" for i in range(300))
    assert len(index) > 10000
    write(cfg.brain_root / "important" / "index.md", index)
    write(cfg.brain_root / "projects" / "second-brain.md", "## 현재 상태\n- 지금 할 일\n")
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert len(ctx) <= CONTEXT_LIMIT
    assert ctx.startswith(SB_GUIDE) and "…(잘림)" in ctx and "- 0번 패턴" in ctx
    assert len(warns) == 1 and "줄임" in warns[0] and str(CONTEXT_LIMIT) in warns[0]


def test_trims_state_before_index(cfg, repo_cwd):
    write(cfg.brain_root / "important" / "index.md", "- 짧은 장기기억\n")
    write(cfg.brain_root / "projects" / "second-brain.md",
          "## 현재 상태\n" + "".join(f"- 할 일 {i} " + "가" * 50 + "\n" for i in range(300)))
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert len(ctx) <= CONTEXT_LIMIT and "- 짧은 장기기억" in ctx and "…(잘림)" in ctx


def test_no_cwd_means_no_project(cfg, tmp_path, monkeypatch):
    repo = tmp_path / "proc-cwd"
    (repo / ".git").mkdir(parents=True)
    write(cfg.brain_root / "projects" / "proc-cwd.md", "## 현재 상태\n- 엉뚱한 프로젝트\n")
    monkeypatch.chdir(repo)
    ctx, _ = build_context(cfg, None, False)
    assert "엉뚱한 프로젝트" not in ctx


def test_non_utf8_index_drops_only_index(cfg, repo_cwd):
    (cfg.brain_root / "important").mkdir(parents=True)
    (cfg.brain_root / "important" / "index.md").write_bytes("장기기억".encode("cp949"))
    write(cfg.brain_root / "projects" / "second-brain.md", "## 현재 상태\n- 지금 할 일\n")
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert "- 지금 할 일" in ctx
    assert warns == ["Second Brain: 장기기억을 읽지 못해 건너뜀 (UnicodeDecodeError)"]


def test_unreadable_project_file_warning_particle(cfg, repo_cwd, monkeypatch):
    write(cfg.brain_root / "projects" / "second-brain.md", "## 현재 상태\n- x\n")

    real = ss._read_text

    def boom(path):
        if path.name == "second-brain.md":
            raise OSError(errno.EIO, "Input/output error")
        return real(path)
    monkeypatch.setattr(ss, "_read_text", boom)  # D83 뒤 원본은 _read_text로만 읽는다
    _, warns = build_context(cfg, repo_cwd, False)
    assert warns == ["Second Brain: 작업 일지를 읽지 못해 건너뜀 (OSError)"]


def test_huge_state_trimmed(cfg, repo_cwd):
    write(cfg.brain_root / "projects" / "second-brain.md",
          "## 현재 상태\n" + "".join(f"- 할 일 {i}\n" for i in range(200000)))
    ctx, warns = build_context(cfg, repo_cwd, False)
    assert len(ctx) <= CONTEXT_LIMIT and "- 할 일 0" in ctx and "…(잘림)" in ctx


# ---- 리뷰 5-3 불변식: call_within의 결과는 꼭 한쪽만 받는다 (부른 쪽 또는 on_late) ----

def test_call_within_result_goes_to_exactly_one_side():
    import random
    import threading
    import time

    from sb.session_start import call_within
    rng = random.Random(3)
    for i in range(300):
        late, done = [], threading.Event()
        delay = rng.choice([0.0, 0.001, 0.002, 0.003, 0.005])

        def fn(i=i, delay=delay):
            time.sleep(delay)
            return i

        def on_late(v):
            late.append(v)
            done.set()
        finished, value = call_within(fn, rng.choice([0.0, 0.001, 0.002, 0.004]), name="t", on_late=on_late)
        if finished:
            assert value == i
            time.sleep(0.01)
            assert late == []
        else:
            assert done.wait(2) and late == [i]


def test_call_within_late_error_is_dropped():
    import threading

    from sb.session_start import call_within
    gate, called = threading.Event(), []

    def fn():
        gate.wait()
        raise OSError("늦은 오류")
    assert call_within(fn, 0.01, name="t", on_late=called.append) == (False, None)
    gate.set()
    import time
    time.sleep(0.05)
    assert called == []


@pytest.mark.parametrize("worker_first", [True, False])
def test_call_within_interrupted_caller_hands_result_to_on_late(monkeypatch, worker_first):
    """기다리던 쪽이 예외(launchd SIGTERM → SystemExit)로 끝나도 결과는 on_late가 꼭 한 번 받는다.
    worker가 먼저 끝났으면 부른 쪽이 넘기고, 아직이면 worker가 끝난 뒤 넘긴다. 전에는 둘 다 놓쳐 lock이 남았다."""
    import threading

    from sb import session_start
    gate, late, done = threading.Event(), [], threading.Event()
    real_join = threading.Thread.join

    def interrupted_join(self, timeout=None):
        if worker_first:
            gate.set()
            real_join(self)  # worker가 결과를 낸 뒤에 끊긴다
        raise SystemExit(143)
    monkeypatch.setattr(threading.Thread, "join", interrupted_join)

    def fn():
        gate.wait(5)
        return "lock"

    def on_late(v):
        late.append(v)
        done.set()
    with pytest.raises(SystemExit):
        session_start.call_within(fn, 10, name="t", on_late=on_late)
    monkeypatch.setattr(threading.Thread, "join", real_join)
    gate.set()
    assert done.wait(5)
    import time
    time.sleep(0.05)
    assert late == ["lock"]
