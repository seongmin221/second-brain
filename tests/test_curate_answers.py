from __future__ import annotations

from datetime import timedelta

import pytest

from curate_util import NOW, TODAY, make_cfg, put
from sb.curate import answers as A
from sb.curate.decisions import read_decisions
from sb.curate.indexes import lines_cap
from sb.messenger import Question, dispatch_answer, mark_answered, record_question

CASES = [("demote", "demote"), ("demote", "keep"), ("demote", "raise"),
         ("promote_full", "swap"), ("promote_full", "skip"),
         ("counter_evidence", "keep"), ("counter_evidence", "revise"), ("counter_evidence", "archive")]


@pytest.fixture
def brain(tmp_path):
    cfg = make_cfg(tmp_path)
    ids = {
        "imp": put(cfg, "important", "장기 노트", "lesson"),
        "x": put(cfg, "base", "올릴 교정", "correction", sessions=["s1", "s2"]),
        "y": put(cfg, "important", "내릴 노트", "fact"),
        "p": put(cfg, "base", "패턴 P", "pattern", kind="작업 방식", evidence=[], counter_evidence=["o1", "o2"]),
    }
    return cfg, ids


def _question(cfg, ids, kind):
    payload = {"demote": {"note_id": ids["imp"], "title": "장기 노트", "why": "full"},
               "promote_full": {"x": ids["x"], "y": ids["y"], "x_title": "올릴 교정", "y_title": "내릴 노트",
                                "reason": "r"},
               "counter_evidence": {"pattern": ids["p"], "title": "패턴 P", "counter": ["o1", "o2"]}}[kind]
    options = {"demote": A.DEMOTE_OPTIONS + (A.RAISE_OPTION,), "promote_full": A.PROMOTE_FULL_OPTIONS,
               "counter_evidence": A.COUNTER_OPTIONS}[kind]
    q = Question(f"{kind}-20261209-ab12", kind, "질문", options, payload)
    record_question(cfg, q)
    return q


def _where(cfg, ids):
    out = {}
    for key, nid in ids.items():
        hits = [p for p in cfg.brain_root.rglob("*.md") if f"id: {nid}\n" in p.read_text()]
        out[key] = hits[0].relative_to(cfg.brain_root).parts[0] if hits else None
    return out


def _snapshot(cfg):
    files = {}
    for p in sorted(cfg.brain_root.rglob("*")):
        if p.is_file() and "questions" not in p.parts:
            files[p.relative_to(cfg.brain_root).as_posix()] = p.read_bytes()
    return files


@pytest.mark.parametrize("kind,value", CASES)
def test_effect_table(brain, kind, value):
    cfg, ids = brain
    q = _question(cfg, ids, kind)
    line = A.handle(cfg, q, value, NOW)
    where, d = _where(cfg, ids), read_decisions(cfg)
    assert d["applied"] == {q.qid: TODAY}
    expected = {
        ("demote", "demote"): (lambda: where["imp"] == "base", "장기 노트를 단기기억으로 내림"),
        ("demote", "keep"): (lambda: where["imp"] == "important" and d["keep"] == {ids["imp"]: TODAY},
                             "장기 노트를 유지 (90일 동안 다시 묻지 않음)"),
        ("demote", "raise"): (lambda: d["lines_raised"] == [q.qid], f"장기기억 줄 상한을 {lines_cap(1)}줄로 늘림"),
        ("promote_full", "swap"): (lambda: where["x"] == "important" and where["y"] == "base",
                                   "내릴 노트를 내리고 올릴 교정을 올림"),
        ("promote_full", "skip"): (lambda: d["skip"] == {ids["x"]: {"date": TODAY, "sessions": ["s1", "s2"]}}
                                   and where["x"] == "base", "올릴 교정은 올리지 않음 (새 근거가 쌓이면 다시 후보)"),
        ("counter_evidence", "keep"): (lambda: d["counter_ack"] == {ids["p"]: ["o1", "o2"]}, "패턴 패턴 P 유지"),
        ("counter_evidence", "revise"): (lambda: d["revise"] == {ids["p"]: TODAY},
                                         "다음 정리 때 패턴 P을(를) 반증을 반영해 고쳐 씀"),
        ("counter_evidence", "archive"): (lambda: where["p"] == "archive", "패턴 P을(를) 보관함(모순)"),
    }[(kind, value)]
    assert expected[0]() and line == expected[1]
    index = (cfg.brain_root / "important" / "index.md")
    if (kind, value) in (("demote", "demote"), ("promote_full", "swap")):
        text = index.read_text()
        assert ("[[장기 노트]]" in text) == (value != "demote")
        if value == "swap":
            assert "[[올릴 교정]]" in text and "[[내릴 노트]]" not in text


@pytest.mark.parametrize("kind,value", CASES)
def test_effect_twice_same(brain, kind, value):
    """처리기가 두 번(또는 끊긴 뒤 루틴이 다시) 불려도 노트·고치기 전 사본·decisions가 한 번과 같다."""
    cfg, ids = brain
    q = _question(cfg, ids, kind)
    A.handle(cfg, q, value, NOW)
    once = _snapshot(cfg)
    A.handle(cfg, q, value, NOW + timedelta(minutes=5))
    assert _snapshot(cfg) == once


def test_dispatch_through_messenger(brain):
    cfg, ids = brain
    q = _question(cfg, ids, "demote")
    assert dispatch_answer(cfg, q.qid, "demote", "U1", NOW) == "장기 노트를 단기기억으로 내림"
    assert dispatch_answer(cfg, q.qid, "demote", "U1", NOW) == "이미 처리됨"


def test_note_gone(brain):
    cfg, ids = brain
    from sb.notes import NoteStore
    s = NoteStore(cfg.brain_root, "r", NOW)
    s.scan()
    s.archive(ids["imp"], "미사용")
    q = _question(cfg, ids, "demote")
    assert A.handle(cfg, q, "demote", NOW) == "장기 노트: 노트가 없음"
    assert read_decisions(cfg)["applied"] == {q.qid: TODAY}


def test_handler_does_not_call_llm(brain, monkeypatch):
    import sb.llm
    monkeypatch.setattr(sb.llm, "run_json", lambda *a, **k: pytest.fail("LLM을 부름"))
    cfg, ids = brain
    for kind, value in CASES:
        A.handle(cfg, _question(cfg, ids, kind), value, NOW)


def test_recheck_answered_question(brain):
    """처리기 안에서 끊김(answered, applied 없음) → 다음 루틴이 같은 효과를 마저 한다. 답한 날은 answer.at."""
    cfg, ids = brain
    q = _question(cfg, ids, "demote")
    yesterday = NOW - timedelta(days=1)
    assert mark_answered(cfg, q.qid, "keep", "U1", yesterday)
    logs = []
    assert A.recheck_answers(cfg, NOW, logs.append) == [q.qid]
    d = read_decisions(cfg)
    assert d["keep"] == {ids["imp"]: yesterday.date().isoformat()} and q.qid in d["applied"]
    assert logs == [f"버튼 답 마저 적용: {q.qid}"]
    assert A.recheck_answers(cfg, NOW, logs.append) == []


def test_recheck_skips_old_answers(brain):
    """applied 기록이 지워질 만큼 오래된 답은 다시 적용하지 않는다(그 사이 다시 올린 노트를 내리지 않게)."""
    cfg, ids = brain
    q = _question(cfg, ids, "demote")
    assert mark_answered(cfg, q.qid, "demote", "U1", NOW - timedelta(days=A.RECHECK_DAYS + 1))
    assert A.recheck_answers(cfg, NOW, lambda s: None) == []
    assert _where(cfg, ids)["imp"] == "important"


@pytest.mark.parametrize("word,pair,expected", [
    ("노트", "을를", "노트를"), ("교정", "을를", "교정을"), ("교정", "은는", "교정은"), ("노트", "은는", "노트는"),
    ("Python", "을를", "Python을(를)"), ("", "을를", "을(를)"),
])
def test_josa(word, pair, expected):
    assert A.josa(word, pair) == expected
