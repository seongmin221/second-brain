from __future__ import annotations

import json

import pytest

from extract_util import NOW, RUN, TODAY, entry, make_cfg, write_inbox
from sb.extract import prompt as P
from sb.extract.sessions import read_session
from sb.notes import OP_SCHEMA, CreateOp, NoteStore


def _sess(cfg, sid, n, text="말", **kw):
    return read_session(write_inbox(cfg, sid, [entry("user", f"{text}{i}", sid=sid, minute=i, **kw) for i in range(n)]))


def _shape(chunks):
    return [[(s.sid, s.start, s.end) for s in c.segments] for c in chunks]


def test_chunks_respect_budget(tmp_path):
    cfg = make_cfg(tmp_path)
    a, b, c = _sess(cfg, "a", 3), _sess(cfg, "b", 2), _sess(cfg, "c", 1)
    size = P._size(a.lines[0])
    chunks = P.make_chunks([(a, 1), (b, 0), (c, 0)], budget=size * 3)
    assert _shape(chunks) == [[("a", 1, 3), ("b", 0, 1)], [("b", 1, 2), ("c", 0, 1)]]
    assert [s.no for s in chunks[1].segments] == [1, 2]
    assert P.make_chunks([(a, 3), (b, 2)]) == []  # 새 줄 없음


def test_big_session_split_and_huge_line_alone(tmp_path):
    cfg = make_cfg(tmp_path)
    a = _sess(cfg, "a", 5)
    size = P._size(a.lines[0])
    assert _shape(P.make_chunks([(a, 0)], budget=size * 2)) == [[("a", 0, 2)], [("a", 2, 4)], [("a", 4, 5)]]
    big = read_session(write_inbox(cfg, "big", [entry("user", "x" * 500, sid="big"), entry("user", "y", sid="big")]))
    assert _shape(P.make_chunks([(big, 0)], budget=100)) == [[("big", 0, 1)], [("big", 1, 2)]]


def test_prompt_contains_numbered_lines_and_context(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    s = _sess(cfg, "s1", 4)
    monkeypatch.setattr(P, "CONTEXT_CHARS", len(P._line_text(1, s.lines[0])) * 2 + 5)
    chunk = P.make_chunks([(s, 3)])[0]
    examples = [{"stage": "extract", "action": "create", "title": f"t{i}", "type": "lesson", "reason": f"r{i}"}
                for i in range(25)]
    text = P.build_prompt(chunk, cfg, TODAY, examples)
    assert "[1.3]" in text and "말3" in text
    ctx = text.split("#### 맥락")[1].split("#### 새 줄")[0]
    assert "[1.1]" in ctx and "[1.2]" in ctx and "[1.0]" not in ctx and "생략" in ctx
    assert "t24" in text and "t5" in text and "t4)" not in text and "[extract/create] t4 " not in text
    assert "프로젝트: second-brain" in text and str(cfg.brain_root) in text and TODAY in text
    assert "{{" not in text


def test_prompt_marks_agent_and_note_lines(tmp_path):
    cfg = make_cfg(tmp_path)
    s = read_session(write_inbox(cfg, "s1", [
        entry("agent", "지시", **{"from": "t10"}), entry("note", "A로 결정", note_kind="decision"),
        entry("qa", items=[{"question": "어느 쪽?", "options": ["A", "B"], "answer": "A"}])]))
    text = P.build_prompt(P.make_chunks([(s, 0)])[0], cfg, TODAY, [])
    assert "다른 에이전트(t10), 사용자 글 아님: 지시" in text
    assert "메모(decision): A로 결정" in text and "어느 쪽?" in text and "→ 답 A" in text


def test_project_falls_back_to_cwd(tmp_path):
    cfg = make_cfg(tmp_path)
    s = read_session(write_inbox(cfg, "s1", [entry("user", "a", project=None, cwd=str(tmp_path / "w" / "proj"))]))
    assert P.segment_project(P.make_chunks([(s, 0)])[0].segments[0]) == "proj"


def test_archived_paths_offered(tmp_path):
    cfg = make_cfg(tmp_path)
    (cfg.brain_root / "archive" / "inbox").mkdir(parents=True)
    (cfg.brain_root / "archive" / "inbox" / "s1.jsonl").write_text("", encoding="utf-8")
    s = _sess(cfg, "s1", 1)
    text = P.build_prompt(P.make_chunks([(s, 0)])[0], cfg, TODAY, [])
    assert str(cfg.brain_root / "archive" / "inbox" / "s1.jsonl") in text


def test_exclusions_from_2b_or_empty(tmp_path, monkeypatch):
    import sys
    import types
    cfg = make_cfg(tmp_path)
    monkeypatch.setitem(sys.modules, "sb.exclude", None)  # 2b 병합 전: import 실패 → 빈 목록
    assert P.exclusions(cfg) == []
    fake = types.ModuleType("sb.exclude")
    fake.active_exclusions = lambda c: [{"title": "x", "cfg": c}]
    monkeypatch.setitem(sys.modules, "sb.exclude", fake)
    assert P.exclusions(cfg) == [{"title": "x", "cfg": cfg}]


def test_schema_is_json_and_embeds_op_schema():
    assert json.loads(json.dumps(P.RESPONSE_SCHEMA))["properties"]["ops"]["items"] == json.loads(json.dumps(OP_SCHEMA))


# ---- 응답 검사 ----

@pytest.fixture
def setup(tmp_path):
    cfg = make_cfg(tmp_path)
    store = NoteStore(cfg.brain_root, RUN, NOW)
    known = store.create(CreateOp("lesson", "있는 노트", "s", "", {}, "r")).note_id
    s = read_session(write_inbox(cfg, "s1", [entry("user", "a"), entry("assistant", "b", minute=1),
                                             entry("note", "중요", minute=2, note_kind="mark", note_id=known),
                                             entry("note", "중요", minute=3, note_kind="mark", note_id="없음")]))
    chunk = P.make_chunks([(s, 1)])[0]
    return store, chunk, known, s


def _create(**kw):
    op = {"op": "create", "type": "lesson", "title": "t", "summary": "s", "body": "", "meta": {}, "reason": "r",
          "project": None}
    op.update(kw)
    return op


def _update(note_id, **kw):
    op = {"op": "update", "id": note_id, "meta": {}, "body": None, "reason": "r"}
    op.update(kw)
    return op


@pytest.mark.parametrize("ops,applied,n_ops,errors", [
    ([{"op": "delete"}], [], 0, ["op 1"]),
    ([_create(), {"op": "create"}], [], 1, ["op 2"]),
    ([], [{"note_id": "없음", "ref": "1.1"}], 0, ["applied 1: 없는 노트"]),
    ([], [{"note_id": "KNOWN", "ref": "1.0"}], 0, ["applied 1: 묶음의 새 줄이 아님"]),   # 맥락 줄
    ([], [{"note_id": "KNOWN", "ref": "9.9"}], 0, ["applied 1: 묶음의 새 줄이 아님"]),
    ([], [{"note_id": "KNOWN", "ref": "x"}], 0, ["applied 1: 묶음의 새 줄이 아님"]),
])
def test_prepare_rejects_only_bad(setup, ops, applied, n_ops, errors):
    store, chunk, known, _ = setup
    applied = [{**a, "note_id": known if a["note_id"] == "KNOWN" else a["note_id"]} for a in applied]
    p = P.prepare({"ops": ops, "applied": applied}, chunk, store)
    assert len(p.ops) == n_ops
    got = [e for e in p.errors if not e.startswith("mark")]
    assert len(got) == len(errors) and all(g.startswith(x) for g, x in zip(got, errors))


def test_prepare_bad_shape(setup):
    store, chunk, _, _ = setup
    with pytest.raises(P.BadResponse):
        P.prepare({"ops": "x"}, chunk, store)


def test_prepare_folds_updates_same_note(setup):
    store, chunk, known, _ = setup
    p = P.prepare({"ops": [_update(known, meta={"tags": ["a"]}, body="첫", reason="r1"), _create(),
                           _update(known, meta={"keywords": ["k"]}, reason="r2")], "applied": []}, chunk, store)
    assert [o["op"] for o in p.ops] == ["update", "create"]
    assert p.ops[0]["meta"] == {"tags": ["a"], "keywords": ["k"]} and p.ops[0]["body"] == "첫"
    assert p.ops[0]["reason"] == "r1 / r2"


def test_events_applied_and_marked(setup):
    store, chunk, known, s = setup
    p = P.prepare({"ops": [], "applied": [{"note_id": known, "ref": "1.1"}, {"note_id": known, "ref": "1.1"}]},
                  chunk, store)
    assert p.events == [{"ts": s.lines[1].entry["ts"], "id": known, "event": "applied"},
                        {"ts": s.lines[2].entry["ts"], "id": known, "event": "marked"}]
    assert any(e.startswith("mark [1.3]: 없는 노트 id") for e in p.errors)


# ---- 리뷰 1-1·4 불변식: 관찰의 sessions는 LLM이 준 그대로다(스크립트가 추측해 채우지 않음). 빠뜨리면 경고이지 거부가 아니다 ----

_EXCL = {"stage": "extract", "action": "create", "title": "틀린 노트", "type": "lesson", "reason": "틀림"}


@pytest.mark.parametrize("layout", ["one", "multi", "exclusion_only", "one_with_exclusion"])
@pytest.mark.parametrize("given", [None, ["s9"], ["a"]])
def test_observation_sessions_never_guessed(tmp_path, layout, given):
    cfg = make_cfg(tmp_path)
    store = NoteStore(cfg.brain_root, RUN, NOW)
    sessions = {"one": [("a", 1)], "multi": [("a", 1), ("b", 1)], "exclusion_only": [],
                "one_with_exclusion": [("a", 1)]}[layout]
    chunks = P.make_chunks([(_sess(cfg, sid, n), 0) for sid, n in sessions])
    chunk = chunks[0] if chunks else P.Chunk([])
    if "exclusion" in layout:
        chunk.new_exclusions = [_EXCL]
    meta = {"weight": 1} if given is None else {"weight": 1, "sessions": given}
    p = P.prepare({"ops": [_create(type="observation", meta=meta)], "applied": []}, chunk, store)
    assert p.ops[0]["meta"] == meta  # 묶음의 세션을 붙이지 않는다
    assert p.errors == []
    assert p.warnings == ([] if given else ["op 1: 관찰에 sessions가 없음"])
