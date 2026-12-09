"""2c 리뷰 2: "내릴 후보" 판정 하나 (curate/demotion.DownGate).

강등 질문(7단계)과 자리 부족 질문의 Y(9단계)가 같은 판정을 쓴다. 판정이 보는 것: 보호(pinned), 이 계획이 이미 정한 노트,
사용자의 유지 결정(KEEP_DAYS 안), 열린 질문(demote의 note_id, promote_full의 x·y).
불변식: 열린 질문 전체에서 노트 하나는 많아야 한 번 내릴 후보로 나온다 → 모든 "바꾸기"에 답해도 장기기억 수가 늘지 않는다.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from curate_util import NOW, TODAY, FakeLlm, make_cfg, make_ctx, put, session, use
from sb.curate import answers as A
from sb.curate.decisions import read_decisions, write_decisions
from sb.messenger import Question, open_questions, record_question
from sb.notes import NoteStore

CONDITIONS = {  # 조건 → 내릴 후보인가
    "none": True,
    "protected": False,
    "keep_in": False,        # 유지 결정 10일 전
    "keep_out": True,        # 유지 결정 100일 전(KEEP_DAYS 밖)
    "open_full_y": False,    # 열린 자리 부족 질문의 Y
    "open_full_x": False,    # 열린 자리 부족 질문의 X
    "open_demote": False,    # 열린 강등 질문
}


def _setup(cfg, cond):
    n = put(cfg, "important", "후보 노트", "lesson", age=200, **({"pinned": True} if cond == "protected" else {}))
    if cond in ("keep_in", "keep_out"):
        d = read_decisions(cfg)
        d["keep"][n] = (NOW.date() - timedelta(days=10 if cond == "keep_in" else 100)).isoformat()
        write_decisions(cfg, d, TODAY)
    if cond.startswith("open_"):
        kind, payload = {
            "open_full_y": ("promote_full", {"x": "20261101-other", "y": n, "x_title": "a", "y_title": "b", "reason": "r"}),
            "open_full_x": ("promote_full", {"x": n, "y": "20261101-other", "x_title": "a", "y_title": "b", "reason": "r"}),
            "open_demote": ("demote", {"note_id": n, "title": "후보 노트", "why": "unused"}),
        }[cond]
        options = A.PROMOTE_FULL_OPTIONS if kind == "promote_full" else A.DEMOTE_OPTIONS
        record_question(cfg, Question(f"{kind}-20261201-open", kind, "열린 질문", options, payload))
    return n


def _new_questions(cfg):
    return [q for q in open_questions(cfg) if not q.qid.endswith("-open")]


@pytest.mark.parametrize("cond", list(CONDITIONS))
@pytest.mark.parametrize("path", ["demote", "full_y"])
def test_down_candidate_table(tmp_path, monkeypatch, path, cond):
    cfg = make_cfg(tmp_path)
    n = _setup(cfg, cond)
    if path == "demote":
        from sb.curate.archive import usage_and_archive
        usage_and_archive(make_ctx(cfg))
        asked = [q for q in _new_questions(cfg) if q.kind == "demote" and q.payload["note_id"] == n]
    else:
        import sb.curate.promotion as PR
        x = put(cfg, "base", "올릴 것", "lesson")
        use(cfg, x, "marked", 1)
        monkeypatch.setattr(PR, "important_fits", lambda notes, raised: False)
        PR.promote(make_ctx(cfg, FakeLlm(lambda p, s: {"decisions": [{"id": x, "promote": True, "reason": "r"}]})))
        asked = [q for q in _new_questions(cfg) if q.kind == "promote_full" and q.payload["y"] == n]
    assert bool(asked) == CONDITIONS[cond]


def _two_corrections(cfg):
    for sid in ("s1", "s2", "s3"):
        session(cfg, sid)
    c1 = put(cfg, "base", "교정 하나", "correction", sessions=["s1", "s2", "s3"])
    c2 = put(cfg, "base", "교정 둘", "correction", sessions=["s1", "s2"])
    return c1, c2


def _important_count(cfg):
    """장기기억 노트 수(목록 파일은 frontmatter가 없다)."""
    return sum(1 for p in (cfg.brain_root / "important").glob("*.md") if p.read_text().startswith("---\n"))


def test_claimed_in_same_plan_is_not_picked_twice(tmp_path, monkeypatch):
    """같은 계획의 두 자리 부족 질문은 서로 다른 Y를 고른다(이번 계획이 정한 노트는 후보가 아님)."""
    import sb.curate.promotion as PR
    cfg = make_cfg(tmp_path)
    put(cfg, "important", "장기 가", "lesson", age=200)
    put(cfg, "important", "장기 나", "lesson", age=200)
    c1, c2 = _two_corrections(cfg)
    monkeypatch.setattr(PR, "important_fits", lambda notes, raised: False)
    PR.promote(make_ctx(cfg, FakeLlm(lambda p, s: {"decisions": [{"id": i, "promote": True, "reason": "r"}
                                                                    for i in (c1, c2)]})))
    ys = [q.payload["y"] for q in open_questions(cfg) if q.kind == "promote_full"]
    assert len(ys) == 2 and len(set(ys)) == 2


def test_demote_question_note_is_not_full_y_in_same_run(tmp_path, monkeypatch):
    """7단계가 강등을 물은 노트를 같은 날 9단계가 Y로 다시 묻지 않는다(전에는 같은 노트를 두 질문에서 물었다)."""
    import sb.curate.promotion as PR
    from sb.curate.archive import usage_and_archive
    cfg = make_cfg(tmp_path)
    old = put(cfg, "important", "안 쓰는 장기", "lesson", age=200)
    x = put(cfg, "base", "올릴 것", "lesson")
    use(cfg, x, "marked", 1)
    ctx = make_ctx(cfg, FakeLlm(lambda p, s: {"decisions": [{"id": x, "promote": True, "reason": "r"}]}))
    usage_and_archive(ctx)
    monkeypatch.setattr(PR, "important_fits", lambda notes, raised: False)
    PR.promote(ctx)
    qs = open_questions(cfg)
    assert [q.payload["note_id"] for q in qs if q.kind == "demote"] == [old]
    assert not [q for q in qs if q.kind == "promote_full"]


def test_swap_answers_over_several_days_stay_within_cap(tmp_path, monkeypatch):
    """여러 날 열린 자리 부족 질문에 모두 "바꾸기"로 답해도 장기기억 수는 그대로다."""
    import sb.curate.promotion as PR
    cfg = make_cfg(tmp_path)
    put(cfg, "important", "장기 가", "lesson", age=60)
    put(cfg, "important", "장기 나", "lesson", age=60)
    c1, c2 = _two_corrections(cfg)
    monkeypatch.setattr(PR, "important_fits", lambda notes, raised: len(notes) <= 2)
    PR.promote(make_ctx(cfg, FakeLlm(lambda p, s: {"decisions": [{"id": c1, "promote": True, "reason": "r"}]})))
    day2 = NOW + timedelta(days=1)
    PR.promote(make_ctx(cfg, FakeLlm(lambda p, s: {"decisions": [{"id": i, "promote": True, "reason": "r"}
                                                                    for i in (c1, c2)]}), run_id="r2", now=day2))
    qs = [q for q in open_questions(cfg) if q.kind == "promote_full"]
    assert sorted(q.payload["x"] for q in qs) == sorted([c1, c2])
    before = _important_count(cfg)
    for q in qs:
        store = NoteStore(cfg.brain_root, f"answer-{q.qid}", day2)
        store.scan()
        A.apply_effect(cfg, store, q, "swap", day2.date().isoformat())
    assert _important_count(cfg) == before == 2


def test_unreadable_note_error_says_what_to_fix(tmp_path):
    """읽지 못한 노트의 오류에 원인(무엇을 고칠지)이 들어간다 (NoteStore._load와 같은 모양)."""
    from sb.curate.facts import read_note
    from sb.notes import OpError
    cfg = make_cfg(tmp_path)
    n = put(cfg, "base", "깨질 노트", "lesson")
    ctx = make_ctx(cfg)
    ctx.store.ids[n].write_text("---\nid: x\nsummary: [\n---\n")
    with pytest.raises(OpError) as e:
        read_note(ctx.store, n)
    msg = str(e.value)
    assert "FrontmatterError: " in msg and msg.split("FrontmatterError: ", 1)[1].strip()
