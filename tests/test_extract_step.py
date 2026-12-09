from __future__ import annotations

import json
from datetime import timedelta

import pytest

from conftest import read_lines
from extract_util import NOW, RUN, FakeLlm, entry, make_cfg, make_ctx, respond, write_inbox
import sb.extract as X
from sb.extract.sessions import read_marks
from sb.frontmatter import parse
from sb.llm import LlmError
from sb.notes import ApplyAborted, CreateOp, NoteStore


@pytest.fixture
def cfg(tmp_path):
    return make_cfg(tmp_path)


def _existing(cfg, title="있는 노트"):
    s = NoteStore(cfg.brain_root, "seed", NOW)
    return s.create(CreateOp("lesson", title, "s", "옛 본문\n", {}, "r")).note_id


def _notes(cfg):
    return sorted(p.relative_to(cfg.brain_root).as_posix() for d in ("base", "projects")
                  for p in (cfg.brain_root / d).rglob("*.md") if p.name != "index.md")


def _usage(cfg):
    p = cfg.brain_root / "usage" / "personal-mac-mini-seongmin.jsonl"
    return read_lines(p) if p.exists() else []


def test_extract_creates_notes_and_moves_marks(cfg):
    write_inbox(cfg, "s1", [entry("user", "CREATE observation A를 고름"), entry("user", "CREATE correction sudo 말고 su"),
                            entry("user", "CREATE project second-brain"), entry("assistant", "알겠음")])
    ctx = make_ctx(cfg)
    r = X.extract(ctx)
    assert r.status == "ok" and r.counts["created"] == 3 and r.counts["calls"] == 1
    assert _notes(cfg) == ["base/A를 고름.md", "base/sudo 말고 su.md", "projects/second-brain.md"]
    obs = parse((cfg.brain_root / "base" / "A를 고름.md").read_text())[0]
    assert obs["sessions"] == ["s1"] and obs["type"] == "observation"
    marks = read_marks(cfg)
    assert marks.sessions["s1"]["line"] == 4 and marks.pending is None
    assert [(i.stage, i.action, i.type) for i in ctx.report.items] == [
        ("extract", "create", "observation"), ("extract", "create", "correction"), ("extract", "create", "project")]


def test_second_run_reads_only_new_lines(cfg):
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 첫째")])
    X.extract(make_ctx(cfg))
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 둘째", minute=5)])
    llm = FakeLlm()
    X.extract(make_ctx(cfg, llm, run_id="run-2"))
    new = llm.prompts[0].split("#### 새 줄")[1]
    ctx_part = llm.prompts[0].split("#### 맥락")[1].split("#### 새 줄")[0]
    assert "[1.1]" in new and "[1.0]" not in new and "[1.0]" in ctx_part
    assert _notes(cfg) == ["base/둘째.md", "base/첫째.md"]
    assert X.extract(make_ctx(cfg, FakeLlm(), run_id="run-3")).message == "새 수집함 없음"


def test_extract_updates_existing_note(cfg):
    old = _existing(cfg)
    write_inbox(cfg, "s1", [entry("user", f"UPDATE {old} 새 본문")])
    ctx = make_ctx(cfg)
    X.extract(ctx)
    item = ctx.report.items[0]
    assert item.action == "update" and item.version is not None
    saved = json.loads((cfg.brain_root / item.version).read_text())
    assert saved["content"].endswith("옛 본문\n")
    assert parse((cfg.brain_root / item.path).read_text())[1] == "새 본문\n"


def test_events_written_with_line_ts(cfg):
    old = _existing(cfg)
    lines = [entry("assistant", f"APPLIED {old}", minute=1),
             entry("note", "중요", minute=2, note_kind="mark", note_id=old)]
    write_inbox(cfg, "s1", lines)
    X.extract(make_ctx(cfg))
    assert _usage(cfg) == [{"ts": lines[0]["ts"], "id": old, "event": "applied"},
                           {"ts": lines[1]["ts"], "id": old, "event": "marked"}]


def test_report_items_saved_per_chunk(cfg, monkeypatch):
    import sb.extract.prompt as P
    monkeypatch.setattr(P, "PROMPT_CHARS", 1)  # 줄마다 한 묶음
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 하나"), entry("user", "CREATE lesson 둘", minute=1)])
    llm = FakeLlm(fail_at=2)
    ctx = make_ctx(cfg, llm)
    with pytest.raises(LlmError):
        X.extract(ctx)
    saved = json.loads((cfg.brain_root / "state" / "reports" / f"{NOW.date()}.json").read_text())
    assert [i["title"] for i in saved["items"]] == ["하나"]  # 첫 묶음은 끝나 보고에 저장됨
    assert read_marks(cfg).sessions["s1"]["line"] == 1 and read_marks(cfg).pending is None


def test_bad_ops_noted_not_fatal(cfg):
    write_inbox(cfg, "s1", [entry("user", "BAD"), entry("user", "CREATE lesson 좋은 노트", minute=1)])
    ctx = make_ctx(cfg)
    r = X.extract(ctx)
    assert r.counts["created"] == 1 and r.counts["rejected"] == 1
    assert ctx.report.notes[-1]["text"] == "추출: 거부 1건 (로그 참고)"


def test_apply_aborted_reports_and_reraises(cfg, monkeypatch):
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 하나"), entry("user", "CREATE lesson 둘", minute=1)])
    import sb.notes
    real = sb.notes.atomic_write_text
    calls = []

    def flaky(path, text):
        calls.append(path)
        if len(calls) == 2:
            raise OSError(28, "디스크 가득 참")
        real(path, text)
    monkeypatch.setattr(sb.notes, "atomic_write_text", flaky)
    ctx = make_ctx(cfg)
    with pytest.raises(ApplyAborted):
        X.extract(ctx)
    assert [i.title for i in ctx.report.items] == ["하나"]
    saved = json.loads((cfg.brain_root / "state" / "reports" / f"{NOW.date()}.json").read_text())
    assert [i["title"] for i in saved["items"]] == ["하나"]
    assert read_marks(cfg).pending is not None
    monkeypatch.setattr(sb.notes, "atomic_write_text", real)
    llm = FakeLlm()
    ctx2 = make_ctx(cfg, llm, run_id="run-2")
    X.extract(ctx2)
    assert llm.prompts == [] and _notes(cfg) == ["base/둘.md", "base/하나.md"]  # LLM 없이 이어서, 중복 없음
    assert [i.title for i in ctx2.report.items] == ["하나", "둘"]  # 같은 날: 앞 항목은 다시 더하지 않음


def test_max_calls_leaves_rest(cfg, monkeypatch):
    import sb.extract.prompt as P
    monkeypatch.setattr(P, "PROMPT_CHARS", 1)
    monkeypatch.setattr(X, "MAX_CALLS", 1)
    write_inbox(cfg, "a", [entry("user", "CREATE lesson 하나", sid="a")])
    write_inbox(cfg, "b", [entry("user", "CREATE lesson 둘", sid="b")])
    ctx = make_ctx(cfg)
    r = X.extract(ctx)
    assert r.counts["calls"] == 1 and r.counts["left"] == 1
    assert ctx.report.notes[-1]["text"] == "추출: 남은 수집함 1세션, 다음 실행에서 이어서"
    X.extract(make_ctx(cfg, run_id="run-2"))
    assert _notes(cfg) == ["base/둘.md", "base/하나.md"]


def test_log_has_no_content(cfg):
    old = _existing(cfg)
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 비밀스러운 제목 아님"), entry("user", f"UPDATE {old} 아주비밀본문")])
    ctx = make_ctx(cfg)
    X.extract(ctx)
    text = "\n".join(ctx.logs)
    assert "아주비밀본문" not in text and "CREATE" not in text and old in text


def test_partial_last_line_not_extracted(cfg):
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 하나")], tail='{"kind": "user", "text": "CREATE lesson 둘')
    X.extract(make_ctx(cfg))
    assert _notes(cfg) == ["base/하나.md"] and read_marks(cfg).sessions["s1"]["line"] == 1


# ---- 세션 정리 ----

@pytest.mark.parametrize("complete,at_end,partial,pending,moved", [
    (True, True, False, False, True),
    (True, False, False, False, False),
    (False, True, False, False, False),
    (True, True, True, False, False),
    (True, True, False, True, False),
])
def test_close_table(cfg, complete, at_end, partial, pending, moved):
    lines = [entry("user", "말"), entry("note", "끝", minute=1, note_kind="end" if complete else "decision")]
    path = write_inbox(cfg, "s1", lines, tail="{조각" if partial else "")
    if at_end:
        X.extract(make_ctx(cfg, FakeLlm(lambda p: {"ops": [], "applied": []})))
    if pending:
        from sb.extract.sessions import write_marks
        m = read_marks(cfg)
        m.pending = {"segments": [{"sid": "s1", "head": "h", "from": 0, "to": 2}], "ops": []}
        write_marks(cfg, m)
    r = X.close_sessions(make_ctx(cfg))
    target = cfg.brain_root / "archive" / "inbox" / "s1.jsonl"
    assert target.exists() is moved and path.exists() is not moved and r.counts["closed"] == int(moved)
    assert ("s1" in read_marks(cfg).sessions) is (at_end and not moved)


def test_close_old_session_without_end(cfg):
    old = (NOW - timedelta(days=31)).isoformat(timespec="seconds")
    write_inbox(cfg, "s1", [entry("user", "말", ts=old)])
    X.extract(make_ctx(cfg, FakeLlm(lambda p: {"ops": [], "applied": []})))
    assert X.close_sessions(make_ctx(cfg)).counts["closed"] == 1


def test_close_name_taken_uses_suffix(cfg):
    (cfg.brain_root / "archive" / "inbox").mkdir(parents=True)
    (cfg.brain_root / "archive" / "inbox" / "s1.jsonl").write_text("앞\n", encoding="utf-8")
    write_inbox(cfg, "s1", [entry("note", "끝", note_kind="end")])
    X.extract(make_ctx(cfg, FakeLlm(lambda p: {"ops": [], "applied": []})))
    X.close_sessions(make_ctx(cfg))
    assert (cfg.brain_root / "archive" / "inbox" / "s1.2.jsonl").exists()


def test_resumed_session_new_file_extracts_from_start(cfg):
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 앞"), entry("note", "끝", minute=1, note_kind="end")])
    X.extract(make_ctx(cfg))
    X.close_sessions(make_ctx(cfg))
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 뒤", minute=30)])
    llm = FakeLlm()
    X.extract(make_ctx(cfg, llm, run_id="run-2"))
    assert "[1.0]" in llm.prompts[0].split("#### 새 줄")[1]
    assert str(cfg.brain_root / "archive" / "inbox" / "s1.jsonl") in llm.prompts[0]
    assert _notes(cfg) == ["base/뒤.md", "base/앞.md"]


def test_mark_left_after_move_is_harmless(cfg):
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 앞"), entry("note", "끝", minute=1, note_kind="end")])
    X.extract(make_ctx(cfg))
    marks_before = read_marks(cfg)
    X.close_sessions(make_ctx(cfg))
    from sb.extract.sessions import write_marks
    write_marks(cfg, marks_before)  # 옮긴 뒤 표시를 지우기 전에 끊긴 것과 같음
    write_inbox(cfg, "s1", [entry("user", "CREATE lesson 뒤", minute=30)])
    X.extract(make_ctx(cfg, run_id="run-2"))
    assert _notes(cfg) == ["base/뒤.md", "base/앞.md"]


# ---- 제외 기록 → 관찰 판단 (D76, 결정 4) ----

def _exclusion(n, title="틀린 노트"):
    return {"v": 1, "op": "exclude", "date": "2026-12-08", "n": n, "stage": "extract", "action": "create",
            "note_id": f"id{n}", "title": title, "type": "lesson", "reason": "틀려서", "at": f"2026-12-08T22:0{n}:00+09:00"}


@pytest.fixture
def excl(monkeypatch):
    items = []
    import sb.extract as X_
    monkeypatch.setattr(X_, "exclusions", lambda cfg: list(items))
    return items


def test_new_exclusion_offered_once(cfg, excl):
    excl.append(_exclusion(1))
    write_inbox(cfg, "s1", [entry("user", "말")])
    llm = FakeLlm()
    X.extract(make_ctx(cfg, llm))
    assert "### 새로 제외된 것" in llm.prompts[0] and "틀린 노트" in llm.prompts[0]
    assert _notes(cfg) == ["base/제외 관찰 틀린 노트.md"]
    write_inbox(cfg, "s1", [entry("user", "더", minute=3)])
    llm2 = FakeLlm()
    X.extract(make_ctx(cfg, llm2, run_id="run-2"))
    assert "### 새로 제외된 것" not in llm2.prompts[0] and "틀린 노트" in llm2.prompts[0]  # 예시로는 계속 줌
    assert _notes(cfg) == ["base/제외 관찰 틀린 노트.md"]


def test_exclusion_only_chunk_when_no_inbox(cfg, excl):
    excl.append(_exclusion(2, "다른 노트"))
    ctx = make_ctx(cfg)
    r = X.extract(ctx)
    assert r.counts["calls"] == 1 and _notes(cfg) == ["base/제외 관찰 다른 노트.md"]
    assert [(i.stage, i.type) for i in ctx.report.items] == [("extract", "observation")]
    assert read_marks(cfg).exclusions_seen == [X.exclusion_key(_exclusion(2))]
    assert X.extract(make_ctx(cfg, run_id="run-2")).message == "새 수집함 없음"


# ---- 가짜 claude로 루틴 한 번 (Task 9) ----

def test_routine_runs_extract_with_fake_claude(tmp_path, monkeypatch):
    import sys
    from pathlib import Path
    from sb import llm
    from test_routine import Env, TODAY
    env = Env(tmp_path)
    fake = Path(__file__).parent / "fake_claude.py"
    wrapper = tmp_path / "claude"
    wrapper.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{fake}' \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("SB_CLAUDE_BIN", str(wrapper))
    monkeypatch.setattr(llm, "RUN_DIR", tmp_path / "sbh" / "run")
    log, out = tmp_path / "fake-log.json", tmp_path / "out.json"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("FAKE_CLAUDE_OUT", str(out))
    out.write_text(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 4,
                               "usage": {}, "total_cost_usd": 0.01, "structured_output": {"ops": [
                                   {"op": "create", "type": "lesson", "title": "결정은 되돌리기 쉬운 쪽",
                                    "summary": "s", "body": "본문\n", "meta": {}, "reason": "세션에서",
                                    "project": None}], "applied": []}}))
    from extract_util import entry as mk
    lines = [mk("user", "되돌리기 쉬운 쪽으로 하자", ts=f"{TODAY}T09:00:00+09:00"),
             mk("note", "끝", ts=f"{TODAY}T09:01:00+09:00", note_kind="end")]
    write_inbox(env.cfg, "s1", lines)
    r = env.run(steps=(("extract", "sb.extract:extract"), ("sessions", "sb.extract:close_sessions")))
    assert r.status == "ran", env.log_text()
    assert (env.brain / "base" / "결정은 되돌리기 쉬운 쪽.md").exists()
    assert (env.brain / "archive" / "inbox" / "s1.jsonl").exists() and not (env.brain / "inbox" / "s1.jsonl").exists()
    report = (env.brain / "reports" / f"{TODAY}.md").read_text()
    assert "## 단기기억" in report and "[[결정은 되돌리기 쉬운 쪽]] — 세션에서" in report
    summary = env.messages()[0]["text"]
    assert "단기기억 1건 (지식 1)" in summary
    got = json.loads(log.read_text())
    assert "--json-schema" in got["argv"] and got["argv"][got["argv"].index("--allowedTools") + 1] == "Read,Grep,Glob"
    assert "[1.0]" in got["stdin"] and "되돌리기 쉬운 쪽으로 하자" in got["stdin"] and got["env_sb_disable"] == "1"
    assert "단계 extract: ok 세션 1개, 만듦 1 · 고침 0 · 거부 0" in env.log_text()


# ---- 리뷰 1-1·4: 제외 검토가 든 묶음의 관찰에 세션을 붙이지 않고, 경고는 거부로 세지 않는다 ----

def test_exclusion_observation_has_no_guessed_session(cfg, excl):
    excl.append(_exclusion(1))
    write_inbox(cfg, "s1", [entry("user", "말")])  # 세션이 하나뿐인 날 (리뷰 1-1의 흔한 경우)
    ctx = make_ctx(cfg)
    r = X.extract(ctx)
    meta = parse((cfg.brain_root / "base" / "제외 관찰 틀린 노트.md").read_text())[0]
    assert "sessions" not in meta
    assert r.counts["rejected"] == 0 and r.counts["warnings"] == 1
    assert ctx.report.notes == [] and any(l.startswith("추출 경고: ") for l in ctx.logs)


def test_warning_not_counted_as_rejection(cfg):
    write_inbox(cfg, "s1", [entry("user", "OBS-NOSESS 세션 빠뜨림"), entry("user", "BAD", minute=1)])
    ctx = make_ctx(cfg)
    r = X.extract(ctx)
    assert (r.counts["rejected"], r.counts["warnings"], r.counts["created"]) == (1, 1, 1)
    assert ctx.report.notes[-1]["text"] == "추출: 거부 1건 (로그 참고)"
