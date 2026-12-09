from __future__ import annotations

from datetime import timedelta

import pytest

from curate_util import NOW, ago, exclude_line, make_cfg, make_ctx, obs, put, ts_ago, use
from sb.curate import archive as AR
from sb.curate.decisions import read_decisions, write_decisions
from sb.messenger import Question, mark_answered, open_questions, record_question


def _top(cfg, nid):
    for p in cfg.brain_root.rglob("*.md"):
        if f"id: {nid}\n" in p.read_text():
            return p.relative_to(cfg.brain_root).parts[0]
    return None


def _run(cfg, **kw):
    ctx = make_ctx(cfg, **kw)
    return ctx, AR.usage_and_archive(ctx)


@pytest.mark.parametrize("type_,days,pinned,expected", [
    ("lesson", 91, False, True), ("lesson", 89, False, False), ("lesson", 91, True, False),
    ("pattern", 91, False, True), ("correction", 91, False, True), ("rejected", 91, False, True),
    ("observation", 91, False, False), ("observation", 366, False, True),
    ("project", 91, False, True), ("project", 30, False, False)])
def test_archive_rule_table(tmp_path, type_, days, pinned, expected):
    cfg = make_cfg(tmp_path)
    extra = {"weight": 1} if type_ == "observation" else {}
    folder = "projects" if type_ == "project" else "base"
    nid = put(cfg, folder, "노트", type_, age=days, pinned=pinned or None, **extra)
    ctx, r = _run(cfg)
    assert (_top(cfg, nid) == "archive") == expected
    if expected:
        item = ctx.report.items[0]
        assert (item.stage, item.action, item.note_id) == ("archive", "archive", nid) and item.version


@pytest.mark.parametrize("created,modified,used,expected", [
    (200, 200, None, True), (200, 50, None, False), (200, 200, 10, False), (200, 200, 100, True)])
def test_activity_is_latest(tmp_path, created, modified, used, expected):
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "base", "노트", "lesson", age=created, modified_age=modified)
    if used is not None:
        use(cfg, nid, "read", used)
    _run(cfg)
    assert (_top(cfg, nid) == "archive") == expected


def test_observation_in_pattern_kept(tmp_path):
    cfg = make_cfg(tmp_path)
    o1 = obs(cfg, "근거 관찰", age=400)
    o2 = obs(cfg, "반증 관찰", age=400)
    put(cfg, "base", "패턴", "pattern", age=10, kind="작업 방식", evidence=[o1], counter_evidence=[o2])
    _run(cfg)
    assert _top(cfg, o1) == "base" and _top(cfg, o2) == "base"


@pytest.mark.parametrize("archived_days,expected", [(100, False), (370, True)])
def test_observation_after_pattern_archived(tmp_path, archived_days, expected):
    cfg = make_cfg(tmp_path)
    o1 = obs(cfg, "근거 관찰", age=400)
    put(cfg, "archive", "옛 패턴", "pattern", age=400, kind="작업 방식", evidence=[o1],
        archived_at=ago(archived_days), archived_reason="미사용")
    _run(cfg)
    assert (_top(cfg, o1) == "archive") == expected


def test_project_uses_last_journal_date(tmp_path):
    cfg = make_cfg(tmp_path)
    body = f"# p\n## 현재 상태\n- x\n## 일지\n### {ago(120)}\n- a\n### {ago(91)}\n- b\n"
    old = put(cfg, "projects", "옛 프로젝트", "project", age=200, modified_age=1, body=body)
    body2 = f"## 일지\n### {ago(10)}\n- a\n"
    new = put(cfg, "projects", "새 프로젝트", "project", age=200, modified_age=200, body=body2)
    _run(cfg)
    assert _top(cfg, old) == "archive" and _top(cfg, new) == "projects"


def test_archive_exclusion_not_reapplied(tmp_path):
    """미사용 보관을 제외(2b가 되돌림)한 다음 날 → 다시 보관하지 않는다 (D76)."""
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "base", "노트", "lesson", age=200)
    exclude_line(cfg, nid, "archive", "archive", ts_ago(1))
    _run(cfg)
    assert _top(cfg, nid) == "base"


def test_supersedes_archives(tmp_path):
    cfg = make_cfg(tmp_path)
    old = put(cfg, "important", "옛 방법", "howto", age=5)
    put(cfg, "base", "새 방법", "howto", age=1, supersedes=[old])
    ctx, r = _run(cfg)
    assert _top(cfg, old) == "archive" and r.counts["superseded"] == 1
    assert ctx.report.items[0].reason == "새 방법이 대체함"


def test_supersede_exclusion_not_reapplied(tmp_path):
    cfg = make_cfg(tmp_path)
    old = put(cfg, "base", "옛 방법", "howto", age=5)
    put(cfg, "base", "새 방법", "howto", age=1, supersedes=old)
    exclude_line(cfg, old, "archive", "archive", ts_ago(1))
    _run(cfg)
    assert _top(cfg, old) == "base"


def test_demote_questions_unused_and_keep(tmp_path):
    cfg = make_cfg(tmp_path)
    unused = put(cfg, "important", "안 쓰는 장기", "lesson", age=200)
    kept = put(cfg, "important", "유지한 장기", "lesson", age=200)
    put(cfg, "important", "쓰는 장기", "lesson", age=5)
    put(cfg, "important", "고정 장기", "lesson", age=200, pinned=True)
    write_decisions(cfg, {**read_decisions(cfg), "keep": {kept: ago(30)}}, ago(0))
    ctx, r = _run(cfg)
    qs = open_questions(cfg)
    assert [(q.kind, q.payload["note_id"], q.payload["why"]) for q in qs] == [("demote", unused, "unused")]
    assert [v for v, _ in qs[0].options] == ["demote", "keep"]
    assert _top(cfg, unused) == "important"   # 자동으로 내리지 않는다
    _run(cfg, now=NOW + timedelta(days=1), run_id="r2")
    assert len(open_questions(cfg)) == 1   # 열린 질문이 있으면 또 만들지 않는다


def test_demote_questions_when_full(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    ids = [put(cfg, "important", f"장기 {i}", "lesson", age=10) for i in range(6)]
    for nid in ids[2:]:
        use(cfg, nid, "marked", 5)
    monkeypatch.setattr(AR, "lines_cap", lambda raised: 8)   # 머리 3줄 + 지식 머리 2줄 + 항목 3개
    _run(cfg)
    qs = open_questions(cfg)
    got = {q.payload["note_id"] for q in qs}
    assert got == {ids[0], ids[1], ids[2]} and all(q.payload["why"] == "full" for q in qs)
    assert all([v for v, _ in q.options] == ["demote", "keep", "raise"] for q in qs)


def test_demote_questions_capped(tmp_path):
    cfg = make_cfg(tmp_path)
    for i in range(8):
        put(cfg, "important", f"안 쓰는 {i}", "lesson", age=200)
    _run(cfg)
    assert len(open_questions(cfg)) == AR.MAX_DEMOTE_QUESTIONS


def test_report_items_undo_with_exclude(tmp_path):
    """보관 항목은 version이 있어 2b 제외로 되돌릴 수 있다."""
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "base", "노트", "lesson", age=200)
    ctx, _ = _run(cfg)
    from sb.notes import NoteStore
    s = NoteStore(cfg.brain_root, "undo", NOW)
    s.scan()
    s.restore(ctx.report.items[0].version)
    assert _top(cfg, nid) == "base"


def test_recheck_answered_question(tmp_path):
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "important", "장기", "lesson", age=5)
    q = Question("demote-20261208-zz99", "demote", "내릴까요?", (("demote", "내리기"), ("keep", "유지")),
                 {"note_id": nid, "title": "장기", "why": "full"})
    record_question(cfg, q)
    assert mark_answered(cfg, q.qid, "demote", "U1", NOW - timedelta(hours=3))
    ctx, r = _run(cfg)
    assert _top(cfg, nid) == "base" and q.qid in read_decisions(cfg)["applied"]
    assert r.counts["rechecked"] == 1 and f"버튼 답 마저 적용: {q.qid}" in ctx.logs
    assert ctx.report.items == []   # 버튼 결과는 보고에 올리지 않는다 (결정 1)


def test_done_today_skips(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "노트", "lesson", age=200)
    _run(cfg)
    put(cfg, "base", "또 노트", "lesson", age=200)
    _, r = _run(cfg, run_id="r2")
    assert r.message == "오늘 이미 함"
