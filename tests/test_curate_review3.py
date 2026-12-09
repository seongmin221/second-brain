"""2c 리뷰 3: 프롬프트에 싣는 관찰 순서, 바꾸기의 Y는 X를 이 답으로 올렸을 때만 내림."""
from __future__ import annotations

import pytest

from curate_util import FakeLlm, make_cfg, make_ctx, obs, put, use
from sb.curate import answers as A
from sb.messenger import Question, open_questions, record_question
from sb.notes import NoteStore

BODY = "## 패턴\n- a\n## Claude가 적용할 때\n- b\n## 예외\n- 아직 없음\n"
KINDS = ("작업 방식", "성향", "의사결정 방식")


# ---- (1) 어느 패턴의 근거도 아닌 관찰이 먼저 실린다 ----

@pytest.mark.parametrize("unused_age", ["older", "newer"])
@pytest.mark.parametrize("rest", ["partial", "full", "mixed"])
def test_never_used_observations_always_fit_prompt(tmp_path, monkeypatch, rest, unused_age):
    """관찰 수백 개 × 쓰임 상태: 한 번도 근거가 안 된 관찰은 (그것만으로 자리가 넘치지 않는 한) 모두 실린다."""
    import sb.curate.patterns as PT
    cfg = make_cfg(tmp_path)
    old, new = (400, 10) if unused_age == "older" else (10, 400)
    unused = [obs(cfg, f"안 쓰인 {i}", sessions=["s1"], age=old) for i in range(40)]
    used = [obs(cfg, f"쓰인 {i}", sessions=["s1"], age=new) for i in range(300)]
    if rest == "partial":
        by_kind = {"작업 방식": used}
    elif rest == "full":
        by_kind = {k: used for k in KINDS}
    else:
        by_kind = {"작업 방식": used, "성향": used[:150], "의사결정 방식": used[:150]}
    for k, ids in by_kind.items():
        put(cfg, "base", f"패턴 {k}", "pattern", kind=k, evidence=ids, body=BODY)
    template = len(PT.TEMPLATE.read_text(encoding="utf-8"))
    monkeypatch.setattr(PT, "PROMPT_CHARS", template + 9000)   # 관찰 줄 60여 개만 들어간다
    llm = FakeLlm(lambda p, s: {"new": [], "updates": []})
    PT.update_patterns(make_ctx(cfg, llm))
    prompt = llm.prompts[0].split("## 지금 있는 패턴")[0]
    assert all(i in prompt for i in unused)
    shown = sum(1 for i in used if i in prompt)
    assert shown < len(used)                                  # 자리가 넘치는 경우를 본다
    if rest == "full":
        assert shown == 0                                     # 모든 종류에 쓰인 관찰은 싣지 않는다
    if rest == "mixed":                                       # 일부에만 쓰인 것 중 실린 것은 "이미 근거" 표시
        assert all("이미 근거" in line for line in prompt.splitlines() if any(i in line for i in used))


# ---- (2) 바꾸기: Y는 X를 이 답으로 올렸을 때만 내린다 ----

def _question(cfg, x, y):
    q = Question("promote_full-20261209-swap", "promote_full", "질문", A.PROMOTE_FULL_OPTIONS,
                 {"x": x, "y": y, "x_title": "올릴 것", "y_title": "장기", "reason": "r", "x_sessions": []})
    record_question(cfg, q)
    return q


def _top(cfg, nid):
    s = NoteStore(cfg.brain_root, "check", None)
    s.scan()
    return s.rel(s.ids[nid]).split("/", 1)[0]


# X의 상태(답할 때) → (X 위치, Y 위치, 되짚는 줄에 들어갈 말)
SWAP = {
    "x_base": ("important", "base", "내리고"),
    "x_up_by_curate": ("important", "important", "이미 장기기억에 있음"),   # 자리가 나서 정리가 먼저 올림
    "x_up_by_hand": ("important", "important", "이미 장기기억에 있음"),     # 사용자가 손으로 옮김(사본 없음)
    "x_up_by_this_answer": ("important", "base", "내리고"),              # 처리기가 X를 옮기고 끊김 → 다시 불림
}


@pytest.mark.parametrize("state", list(SWAP))
def test_swap_lowers_y_only_when_this_answer_raises_x(tmp_path, state):
    from curate_util import NOW
    cfg = make_cfg(tmp_path)
    x = put(cfg, "base", "올릴 것", "lesson")
    y = put(cfg, "important", "장기", "lesson", age=60)
    q = _question(cfg, x, y)
    if state != "x_base":
        run = {"x_up_by_curate": "run-curate", "x_up_by_this_answer": f"answer-{q.qid}"}.get(state)
        if run is None:
            src = NoteStore(cfg.brain_root, "hand", NOW)
            src.scan()
            path = src.ids[x]
            path.rename(cfg.brain_root / "important" / path.name)
        else:
            s = NoteStore(cfg.brain_root, run, NOW)
            s.scan()
            s.move_tier(x, "important")
    line = A.handle(cfg, q, "swap", NOW)
    want_x, want_y, word = SWAP[state]
    assert (_top(cfg, x), _top(cfg, y)) == (want_x, want_y)
    assert word in line


def test_room_path_raises_open_question_x_and_later_swap_keeps_y(tmp_path, monkeypatch):
    """열린 자리 부족 질문(x=A, y=B)이 있는데 자리가 나 정리가 A를 올림 → 보고에 적고, 나중의 바꾸기는 B를 내리지 않는다."""
    import sb.curate.promotion as PR
    from curate_util import NOW
    cfg = make_cfg(tmp_path)
    a = put(cfg, "base", "올릴 것", "lesson")
    use(cfg, a, "marked", 1)
    b = put(cfg, "important", "장기", "lesson", age=60)
    q = _question(cfg, a, b)
    monkeypatch.setattr(PR, "important_fits", lambda notes, raised: True)
    ctx = make_ctx(cfg, FakeLlm(lambda p, s: {"decisions": [{"id": a, "promote": True, "reason": "r"}]}))
    PR.promote(ctx)
    assert _top(cfg, a) == "important"
    assert any("열린 자리 부족 질문의 답은 다른 노트를 내리지 않음" in n["text"] for n in ctx.report.notes)
    assert [o.qid for o in open_questions(cfg)] == [q.qid]
    A.handle(cfg, q, "swap", NOW)
    assert (_top(cfg, a), _top(cfg, b)) == ("important", "important")
