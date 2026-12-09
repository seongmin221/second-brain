from __future__ import annotations

from datetime import timedelta

import pytest

from curate_util import NOW, FakeLlm, exclude_line, make_cfg, make_ctx, obs, put, session, ts_ago
from sb.curate import patterns as PT
from sb.curate.decisions import read_decisions, write_decisions
from sb.messenger import open_questions
from sb.notes import NoteStore

BODY = "## 패턴\n- 작게 나눈다\n## Claude가 적용할 때\n- 작게 나눠 제안\n## 예외\n- 아직 없음\n"


@pytest.fixture
def env(tmp_path):
    cfg = make_cfg(tmp_path)
    for sid in ("s1", "s2", "s3"):
        session(cfg, sid)
    ids = {
        "o1": obs(cfg, "관찰1", sessions=["s1"], weight=2, age=3),
        "o2": obs(cfg, "관찰2", sessions=["s2"], weight=2, age=2),
        "o3": obs(cfg, "관찰3", sessions=["s3"], weight=2, age=1),
        "o1b": obs(cfg, "관찰1b", sessions=["s1"], weight=3, age=1),
        "fake": obs(cfg, "지어낸 세션", sessions=["없는세션"], weight=3, age=1),
    }
    return cfg, ids


def _new(evidence, title="작게 나누기"):
    return {"title": title, "summary": "작게 나눈다", "kind": "작업 방식", "body": BODY, "evidence": evidence,
            "tags": ["방식"], "reason": "세 세션에서 작게 나눔"}


def _upd(pid, add_evidence=(), add_counter=(), summary=None, body=None):
    return {"id": pid, "add_evidence": list(add_evidence), "add_counter": list(add_counter), "summary": summary,
            "body": body, "reason": "근거 더함"}


def _llm(new=(), updates=()):
    return FakeLlm(lambda p, s: {"new": list(new), "updates": list(updates)})


def _pattern(store, ctx_or_cfg=None):
    return [n for n in (store.get(i) for i in store.ids) if n.meta.get("type") == "pattern"]


def _store(cfg):
    s = NoteStore(cfg.brain_root, "check", NOW)
    s.scan()
    return s


def test_creates_pattern_over_threshold(env):
    cfg, ids = env
    llm = _llm([_new([ids["o1"], ids["o2"], ids["o3"]])])
    ctx = make_ctx(cfg, llm)
    r = PT.update_patterns(ctx)
    [p] = _pattern(_store(cfg))
    assert p.meta["evidence"] == [ids["o1"], ids["o2"], ids["o3"]] and p.meta["confidence"] == 6
    assert p.meta["kind"] == "작업 방식" and p.meta["tags"] == ["방식"]
    item = ctx.report.items[0]
    assert (item.stage, item.action, item.reason) == ("patterns", "create", "세 세션에서 작게 나눔")
    assert r.counts["created"] == 1 and len(llm.prompts) == 1


@pytest.mark.parametrize("keys,ok", [
    (["o1", "o2", "o3"], True), (["o1"], False), (["o1", "o1b"], False),     # o1b는 o1과 같은 세션
    (["o1", "fake"], False), (["o1", "o2", "없는 id"], False)])           # 지어낸 세션은 세지 않음, 없는 id 빼면 4점
def test_threshold_table(env, keys, ok):
    cfg, ids = env
    ctx = make_ctx(cfg, _llm([_new([ids.get(k, k) for k in keys])]))
    r = PT.update_patterns(ctx)
    assert (len(_pattern(_store(cfg))) == 1) == ok
    assert (r.counts["rejected"] == 0) == ok


def test_update_adds_evidence_and_counter(env):
    cfg, ids = env
    pid = put(cfg, "base", "패턴", "pattern", kind="작업 방식", evidence=[ids["o1"], ids["o2"]],
              confidence=4, body=BODY)
    ctx = make_ctx(cfg, _llm(updates=[_upd(pid, [ids["o3"], ids["o1"]], [ids["o1b"]])]))
    PT.update_patterns(ctx)
    p = _store(cfg).get(pid)
    assert p.meta["evidence"] == [ids["o1"], ids["o2"], ids["o3"]] and p.meta["confidence"] == 6
    assert p.meta["counter_evidence"] == [ids["o1b"]] and p.body == BODY
    item = ctx.report.items[0]
    assert (item.action, item.note_id) == ("update", pid) and item.version


def test_update_unknown_pattern_and_duplicate(env):
    cfg, ids = env
    pid = put(cfg, "base", "패턴", "pattern", kind="작업 방식", evidence=[ids["o1"]], body=BODY)
    ctx = make_ctx(cfg, _llm(updates=[_upd("없는", [ids["o2"]]), _upd(pid, [ids["o2"]]), _upd(pid, [ids["o3"]])]))
    r = PT.update_patterns(ctx)
    assert r.counts["updated"] == 1 and r.counts["rejected"] == 2
    assert _store(cfg).get(pid).meta["evidence"] == [ids["o1"], ids["o2"]]


def test_counter_question_once(env):
    cfg, ids = env
    pid = put(cfg, "base", "패턴", "pattern", kind="작업 방식", evidence=[ids["o1"], ids["o2"]], body=BODY)
    PT.update_patterns(make_ctx(cfg, _llm(updates=[_upd(pid, add_counter=[ids["o3"], ids["o1b"]])])))
    qs = open_questions(cfg)
    assert [(q.kind, q.payload["pattern"], q.payload["counter"]) for q in qs] == \
        [("counter_evidence", pid, [ids["o3"], ids["o1b"]])]
    obs(cfg, "새 관찰", sessions=["s2"], weight=1, age=0)
    PT.update_patterns(make_ctx(cfg, _llm(), now=NOW + timedelta(days=1), run_id="r2"))
    assert len(open_questions(cfg)) == 1   # 열린 질문이 있어 또 만들지 않는다


def test_counter_ack_not_counted(env):
    cfg, ids = env
    pid = put(cfg, "base", "패턴", "pattern", kind="작업 방식", evidence=[ids["o1"]],
              counter_evidence=[ids["o3"], ids["o1b"]], body=BODY)
    write_decisions(cfg, {**read_decisions(cfg), "counter_ack": {pid: [ids["o3"], ids["o1b"]]}}, "2026-12-09")
    PT.update_patterns(make_ctx(cfg, _llm()))
    assert open_questions(cfg) == []


def test_revise_cleared_after_rewrite(env):
    cfg, ids = env
    pid = put(cfg, "base", "패턴", "pattern", kind="작업 방식", evidence=[ids["o1"], ids["o2"]],
              counter_evidence=[ids["o3"], ids["o1b"]], body=BODY)
    write_decisions(cfg, {**read_decisions(cfg), "revise": {pid: "2026-12-08"}}, "2026-12-09")
    new_body = BODY.replace("- 아직 없음", "- 급할 때는 한 번에")
    llm = _llm(updates=[_upd(pid, body=new_body)])
    PT.update_patterns(make_ctx(cfg, llm))
    assert "반증을 반영해 다시 쓰기" in llm.prompts[0]
    d = read_decisions(cfg)
    assert d["revise"] == {} and d["counter_ack"] == {pid: [ids["o3"], ids["o1b"]]}
    assert _store(cfg).get(pid).body == new_body and open_questions(cfg) == []


def test_excluded_pattern_needs_new_obs(env):
    cfg, ids = env
    old = put(cfg, "archive", "뺀 패턴", "pattern", kind="작업 방식", evidence=[ids["o1"], ids["o2"], ids["o3"]],
              archived_reason="제외", archived_at="2026-12-09")
    exclude_line(cfg, old, "patterns", "create", ts_ago(0.5))
    ctx = make_ctx(cfg, _llm([_new([ids["o1"], ids["o2"], ids["o3"]])]))
    r = PT.update_patterns(ctx)
    assert r.counts["created"] == 0 and r.counts["rejected"] == 1
    session(cfg, "s4")
    o4 = obs(cfg, "다음 날 관찰", sessions=["s4"], weight=2, age=-1)
    later = make_ctx(cfg, _llm([_new([ids["o1"], ids["o2"], o4])]), now=NOW + timedelta(days=1), run_id="r2")
    assert PT.update_patterns(later).counts["created"] == 1


def test_no_llm_without_observations(tmp_path):
    cfg = make_cfg(tmp_path)
    llm = _llm()
    r = PT.update_patterns(make_ctx(cfg, llm))
    assert llm.prompts == [] and r.message == "새 관찰 없음"


def test_no_llm_below_threshold_without_patterns(tmp_path):
    cfg = make_cfg(tmp_path)
    session(cfg, "s1")
    obs(cfg, "하나", sessions=["s1"], weight=2)
    llm = _llm()
    PT.update_patterns(make_ctx(cfg, llm))
    assert llm.prompts == []


def test_no_llm_again_without_new_observations(env):
    """지난 정리 뒤 새 관찰이 없으면 같은 입력으로 LLM을 다시 부르지 않는다."""
    cfg, ids = env
    llm = _llm()
    PT.update_patterns(make_ctx(cfg, llm))
    assert len(llm.prompts) == 1
    PT.update_patterns(make_ctx(cfg, llm, now=NOW + timedelta(days=1), run_id="r2"))
    assert len(llm.prompts) == 1
    obs(cfg, "새 관찰", sessions=["s2"], weight=1, age=-2)   # 셋째 날 추출됨
    PT.update_patterns(make_ctx(cfg, llm, now=NOW + timedelta(days=2), run_id="r3"))
    assert len(llm.prompts) == 2
    PT.update_patterns(make_ctx(cfg, llm, now=NOW + timedelta(days=3), run_id="r4"))
    assert len(llm.prompts) == 2   # 그날 정리가 이미 본 것


def test_prompt_lists_observations_with_used_kinds(env):
    cfg, ids = env
    put(cfg, "base", "패턴", "pattern", kind="작업 방식", evidence=[ids["o1"]], counter_evidence=[ids["o2"]],
        body=BODY)
    llm = _llm()
    PT.update_patterns(make_ctx(cfg, llm))
    prompt = llm.prompts[0]
    obs_part = prompt.split("## 아직 근거로 쓸 수 있는 관찰")[1].split("## 지금 있는 패턴")[0]
    lines = {i: next((l for l in obs_part.splitlines() if i in l), "") for i in ("o1", "o2", "o3") for i in [ids[i]]}
    assert "이미 근거" not in lines[ids["o3"]]
    # 다른 종류의 패턴에는 아직 쓸 수 있으므로 보이되, 이미 쓰인 종류를 적는다
    assert "| 이미 근거: 작업 방식 |" in lines[ids["o1"]] and "| 이미 근거: 작업 방식 |" in lines[ids["o2"]]
    assert "| 세션 1 | 새 |" in obs_part and "| 세션 0 | 새 |" in obs_part   # 지어낸 세션은 0
    assert "근거 1개·2점 | 반증 1개" in prompt


def test_bad_response_fails_step(env):
    cfg, _ = env
    with pytest.raises(PT.BadResponse):
        PT.update_patterns(make_ctx(cfg, FakeLlm(lambda p, s: {"new": "x"})))
    from sb.curate.journal import read_journal
    assert read_journal(cfg, "2026-12-09").pending is None
