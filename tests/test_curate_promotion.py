from __future__ import annotations

from datetime import timedelta

import pytest

from curate_util import NOW, FakeLlm, exclude_line, make_cfg, make_ctx, obs, put, session, ts_ago, use
from sb.curate import promotion as PR
from sb.curate.decisions import read_decisions, write_decisions
from sb.curate.facts import exclusion_index, load_notes, read_usage
from sb.messenger import open_questions
from sb.notes import NoteStore


def _yes(reason="자주 씀"):
    """후보 전부 올리라고 답하는 가짜 LLM."""
    import re

    def fn(prompt, schema):
        ids = re.findall(r"^- (\S+) \| ", prompt.split("## 후보")[1].split("## 사용자가")[0], re.M)
        return {"decisions": [{"id": i, "promote": True, "reason": reason} for i in ids]}
    return FakeLlm(fn)


def _cands(cfg, now=NOW):
    ctx = make_ctx(cfg, now=now)
    notes = load_notes(ctx.store)
    return [c.note.id for c in PR.candidates(ctx, notes, read_usage(cfg.brain_root, ctx.now.tzinfo),
                                             read_decisions(cfg), exclusion_index(cfg))]


def _top(cfg, nid):
    for p in cfg.brain_root.rglob("*.md"):
        if f"id: {nid}\n" in p.read_text():
            return p.relative_to(cfg.brain_root).parts[0]
    return None


def _case(cfg, case):
    for sid in ("s1", "s2", "s3", "s4"):
        session(cfg, sid)
    if case.startswith("lesson"):
        nid = put(cfg, "base", "교훈", "lesson", age=30)
        if case == "lesson score 3":
            for d in (1, 2, 3):
                use(cfg, nid, "applied", d)
        elif case == "lesson score 2":
            use(cfg, nid, "applied", 1)
            use(cfg, nid, "applied", 2)
            use(cfg, nid, "applied", 100)   # 90일 밖
        elif case == "lesson marked once":
            use(cfg, nid, "marked", 1)
        return nid
    if case.startswith("pattern"):
        days = {"pattern 12점 2일": (1, 2, 2)}.get(case, (1, 2, 3))
        ev = [obs(cfg, f"관찰{i}", sessions=[f"s{i + 1}"], weight=2, explicit=True, age=d) for i, d in enumerate(days)]
        counter = []
        if case in ("pattern 최근 반증", "pattern 반증 ack"):
            counter = [obs(cfg, "반증", sessions=["s4"], weight=1, age=5)]
        nid = put(cfg, "base", "패턴", "pattern", kind="작업 방식", evidence=ev, counter_evidence=counter or None)
        if case == "pattern 반증 ack":
            write_decisions(cfg, {**read_decisions(cfg), "counter_ack": {nid: counter}}, "2026-12-09")
        return nid
    if case.startswith("correction"):
        sessions = {"correction 실제 세션 2": ["s1", "s2"], "correction 세션 1": ["s1"],
                    "correction 지어낸 세션 포함 2": ["s1", "지어냄"], "correction sessions 없음": None}[case]
        return put(cfg, "base", "교정", "correction", sessions=sessions)
    if case == "observation":
        nid = obs(cfg, "관찰", sessions=["s1"])
        use(cfg, nid, "marked", 1)
        return nid
    nid = put(cfg, "projects", "proj", "project")
    use(cfg, nid, "marked", 1)
    return nid


@pytest.mark.parametrize("case,candidate", [
    ("lesson score 3", True), ("lesson score 2", False), ("lesson marked once", True),
    ("pattern 12점 3일", True), ("pattern 12점 2일", False), ("pattern 최근 반증", False),
    ("pattern 반증 ack", True), ("correction 실제 세션 2", True), ("correction 세션 1", False),
    ("correction 지어낸 세션 포함 2", False), ("correction sessions 없음", False), ("observation", False),
    ("project", False)])
def test_candidate_table(tmp_path, case, candidate):
    cfg = make_cfg(tmp_path)
    nid = _case(cfg, case)
    assert (nid in _cands(cfg)) == candidate


def test_excluded_promotion_counts_after_move(tmp_path):
    """승급 → 제외(2b가 move_tier로 되돌림) → 그 전 사용은 세지 않는다. 그 뒤 새 사용이 문턱을 넘으면 다시 후보."""
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "base", "교훈", "lesson", age=30)
    for d in (5, 6, 7):
        use(cfg, nid, "applied", d)
    s = NoteStore(cfg.brain_root, "r-up", NOW - timedelta(days=4))
    s.scan()
    s.move_tier(nid, "important")
    s2 = NoteStore(cfg.brain_root, "r-down", NOW - timedelta(days=3))
    s2.scan()
    s2.move_tier(nid, "base")
    exclude_line(cfg, nid, "promote", "move_tier", ts_ago(3))
    assert nid not in _cands(cfg)
    for d in (1, 1.5, 2):
        use(cfg, nid, "applied", d)
    assert nid in _cands(cfg)


def test_skip_counts_after(tmp_path):
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "base", "교훈", "lesson", age=30)
    for d in (3, 4, 5):
        use(cfg, nid, "applied", d)
    write_decisions(cfg, {**read_decisions(cfg), "skip": {nid: {"date": (NOW - timedelta(days=2)).date().isoformat(),
                                                                "sessions": []}}}, "2026-12-09")
    assert nid not in _cands(cfg)
    use(cfg, nid, "marked", 0.5)
    assert nid in _cands(cfg)


@pytest.mark.parametrize("new_sessions,candidate", [(["s3"], False), (["s3", "s4"], True)])
def test_correction_new_sessions_after_exclusion(tmp_path, new_sessions, candidate):
    cfg = make_cfg(tmp_path)
    for sid in ("s1", "s2", "s3", "s4"):
        session(cfg, sid)
    nid = put(cfg, "base", "교정", "correction", sessions=["s1", "s2"])
    s = NoteStore(cfg.brain_root, "r-up", NOW - timedelta(days=4))
    s.scan()
    s.move_tier(nid, "important")
    s2 = NoteStore(cfg.brain_root, "r-down", NOW - timedelta(days=3))
    s2.scan()
    s2.move_tier(nid, "base")
    assert nid not in _cands(cfg)
    from sb.notes import UpdateOp
    s3 = NoteStore(cfg.brain_root, "r-ext", NOW - timedelta(days=1))
    s3.scan()
    s3.update(UpdateOp(nid, {"sessions": ["s1", "s2"] + new_sessions}, None, "r"))
    assert (nid in _cands(cfg)) == candidate


def test_llm_decides_and_reports_reason(tmp_path):
    cfg = make_cfg(tmp_path)
    a = put(cfg, "base", "올릴 것", "lesson")
    b = put(cfg, "base", "안 올릴 것", "lesson")
    for nid in (a, b):
        use(cfg, nid, "marked", 1)
    llm = FakeLlm(lambda p, s: {"decisions": [{"id": a, "promote": True, "reason": "여러 작업에 씀"},
                                              {"id": b, "promote": False, "reason": "좁음"}]})
    ctx = make_ctx(cfg, llm)
    r = PR.promote(ctx)
    assert _top(cfg, a) == "important" and _top(cfg, b) == "base"
    [item] = ctx.report.items
    assert (item.stage, item.action, item.note_id, item.reason) == ("promote", "move_tier", a, "여러 작업에 씀")
    assert item.version and r.counts["promoted"] == 1
    assert "important/index.md" not in [i.path for i in ctx.report.items]


def test_per_day_cap(tmp_path):
    cfg = make_cfg(tmp_path)
    ids = [put(cfg, "base", f"교훈 {i:02d}", "lesson") for i in range(12)]
    for nid in ids:
        use(cfg, nid, "marked", 1)
    ctx = make_ctx(cfg, _yes())
    r = PR.promote(ctx)
    assert r.counts["promoted"] == PR.PROMOTE_PER_DAY
    assert sum(_top(cfg, n) == "important" for n in ids) == PR.PROMOTE_PER_DAY
    assert any("2건은 다음 정리에서" in n["text"] for n in ctx.report.notes)


def test_full_asks_question_and_does_not_move(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    low = put(cfg, "important", "덜 쓰는 장기", "lesson", age=60)
    high = put(cfg, "important", "자주 쓰는 장기", "lesson", age=60)
    pinned = put(cfg, "important", "고정 장기", "lesson", age=200, pinned=True)
    use(cfg, high, "marked", 2)
    x = put(cfg, "base", "올릴 것", "lesson")
    use(cfg, x, "marked", 1)
    monkeypatch.setattr(PR, "important_fits", lambda notes, raised: len(notes) <= 3)
    ctx = make_ctx(cfg, _yes())
    r = PR.promote(ctx)
    assert _top(cfg, x) == "base" and ctx.report.items == []
    [q] = open_questions(cfg)
    assert q.kind == "promote_full" and q.payload["x"] == x and q.payload["y"] == low
    assert [v for v, _ in q.options] == ["swap", "skip"] and q.payload["reason"] == "자주 씀"
    assert pinned != q.payload["y"] and r.counts["questions"] == 1
    PR.promote(make_ctx(cfg, _yes(), now=NOW + timedelta(days=1), run_id="r2"))
    assert len(open_questions(cfg)) == 1   # 열린 질문이 있으면 또 묻지 않는다


def test_rejects_unknown_ids(tmp_path):
    cfg = make_cfg(tmp_path)
    a = put(cfg, "base", "후보", "lesson")
    use(cfg, a, "marked", 1)
    other = put(cfg, "base", "후보 아님", "lesson")
    llm = FakeLlm(lambda p, s: {"decisions": [{"id": other, "promote": True, "reason": "r"},
                                              {"id": a, "promote": True, "reason": "r"},
                                              {"id": a, "promote": False, "reason": "r"}]})
    r = PR.promote(make_ctx(cfg, llm))
    assert _top(cfg, other) == "base" and _top(cfg, a) == "important" and r.counts["rejected"] == 2


def test_no_llm_without_candidates(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "안 쓰는 교훈", "lesson")
    llm = _yes()
    r = PR.promote(make_ctx(cfg, llm))
    assert llm.prompts == [] and r.message == "승급 후보 없음"


def test_already_important_not_candidate(tmp_path):
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "important", "이미 장기", "lesson")
    use(cfg, nid, "marked", 1)
    assert _cands(cfg) == []


def test_entry_points_stay_functions():
    """하위 모듈을 import해도 STEPS·ANSWER_HANDLERS가 가리키는 이름이 모듈로 덮이지 않는다."""
    import importlib

    import sb.curate
    from sb.messenger import ANSWER_HANDLERS
    from sb.routine import STEPS
    for mod in ("facts", "journal", "decisions", "indexes", "archive", "patterns", "promotion", "linting", "answers"):
        importlib.import_module(f"sb.curate.{mod}")
    for target in [t for _, t in STEPS if t.startswith("sb.curate:")] + list(ANSWER_HANDLERS.values()):
        assert callable(getattr(sb.curate, target.split(":")[1])) and \
            not isinstance(getattr(sb.curate, target.split(":")[1]), type(sb.curate)), target
