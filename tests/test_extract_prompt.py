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


def _fixed(cfg, examples=()):
    return len(P.build_prompt(P.Chunk([]), cfg, TODAY, list(examples))) - len(P._NO_SESSIONS)


def _seg_cost(cfg, s, i, j, no=1):
    """구간 하나가 프롬프트에 더하는 글자 수 (머리·맥락·새 줄)."""
    return len(P._render_segment(P.Segment(no, s, i, j), cfg.brain_root))


def test_chunks_split_by_rendered_size(tmp_path):
    cfg = make_cfg(tmp_path)
    a, b, c = _sess(cfg, "a", 3), _sess(cfg, "b", 2), _sess(cfg, "c", 1)
    # a의 1–3, b의 0–1이 꼭 들어가는 크기: 실제 렌더 길이로 잰다
    limit = _fixed(cfg) + _seg_cost(cfg, a, 1, 3) + 2 + _seg_cost(cfg, b, 0, 1, no=2)
    chunks = P.make_chunks([(a, 1), (b, 0), (c, 0)], cfg, TODAY, limit=limit)
    assert _shape(chunks)[0] == [("a", 1, 3), ("b", 0, 1)]
    assert [s.no for c_ in chunks for s in c_.segments][:2] == [1, 2] and chunks[1].segments[0].no == 1
    assert all(len(P.build_prompt(c_, cfg, TODAY, [])) <= limit for c_ in chunks)
    assert P.make_chunks([(a, 3), (b, 2)], cfg) == []  # 새 줄 없음


# ---- 리뷰 1-3 불변식: 렌더한 프롬프트 전체가 상한 안이고, 새 줄은 어느 묶음엔가 정확히 한 번 ----

def _check(chunks, cfg, sessions, examples, limit):
    seen = []
    for c in chunks:
        assert len(P.build_prompt(c, cfg, TODAY, examples)) <= limit
        seen += [(seg.sid, n) for seg in c.segments for n in range(seg.start, seg.end)]
    want = [(s.sid, n) for s, start in sessions for n in range(start, len(s.lines))]
    assert sorted(seen) == sorted(want) and len(seen) == len(set(seen))


_BIG_EX = [{"stage": "extract", "action": "create", "title": "t" * 300, "type": "lesson", "reason": "r" * 3000}
           for _ in range(30)]


@pytest.mark.parametrize("n_sessions", [1, 4, 25])
@pytest.mark.parametrize("context_chars", [0, 3_000, 60_000])  # 이미 추출한 앞 줄의 길이
@pytest.mark.parametrize("line_chars,n_new", [(40, 3), (6_000, 6), (50_000, 2)])  # 새 줄 길이 × 개수
def test_prompt_never_over_limit_table(tmp_path, n_sessions, context_chars, line_chars, n_new):
    cfg = make_cfg(tmp_path)
    n_ctx = 0 if not context_chars else 6
    sessions = []
    for k in range(n_sessions):
        sid = f"s{k}"
        lines = [entry("user", "c" * (context_chars // n_ctx), sid=sid, minute=i) for i in range(n_ctx)]
        lines += [entry("user", "n" * line_chars, sid=sid, minute=n_ctx + i) for i in range(n_new)]
        sessions.append((read_session(write_inbox(cfg, sid, lines)), n_ctx))
    chunks = P.make_chunks(sessions, cfg, TODAY, _BIG_EX)
    _check(chunks, cfg, sessions, _BIG_EX, P.PROMPT_CHARS)


def test_worst_single_line_fits_alone(tmp_path):
    """조각 상한의 최악 합: 큰 제외 예시 + 끝난 앞부분 파일 여럿 + 꽉 찬 맥락 + 아주 긴 줄 하나 ≤ 상한."""
    cfg = make_cfg(tmp_path)
    arch = cfg.brain_root / "archive" / "inbox"
    arch.mkdir(parents=True)
    for n in range(40):
        (arch / f"{'w' * 100}.{n}.jsonl").write_text("", encoding="utf-8")
    sid = "w" * 100
    lines = [entry("assistant", "c" * 9_000, sid=sid, minute=i) for i in range(5)]
    lines.append(entry("user", "n" * 500_000, sid=sid, minute=9))
    s = read_session(write_inbox(cfg, sid, lines))
    chunks = P.make_chunks([(s, 5)], cfg, TODAY, _BIG_EX)
    assert len(chunks) == 1
    text = P.build_prompt(chunks[0], cfg, TODAY, _BIG_EX)
    assert len(text) <= P.PROMPT_CHARS and "생략" in text


def test_new_exclusions_get_own_chunks(tmp_path):
    cfg = make_cfg(tmp_path)
    s = _sess(cfg, "a", 2)
    ex = [dict(_BIG_EX[0], n=i) for i in range(300)]  # 한 묶음에 다 안 들어감
    chunks = P.make_chunks([(s, 0)], cfg, TODAY, [], ex)
    ex_chunks = [c for c in chunks if c.new_exclusions]
    assert len(ex_chunks) > 1 and all(not c.segments for c in ex_chunks)  # 세션 줄과 섞지 않음
    assert sum((c.new_exclusions for c in ex_chunks), []) == ex
    _check(chunks, cfg, [(s, 0)], [], P.PROMPT_CHARS)


def test_prompt_contains_numbered_lines_and_context(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    s = _sess(cfg, "s1", 4)
    monkeypatch.setattr(P, "CONTEXT_CHARS", len(P._line_text(1, s.lines[0])) * 2 + 5)
    chunk = P.make_chunks([(s, 3)], cfg)[0]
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
    text = P.build_prompt(P.make_chunks([(s, 0)], cfg)[0], cfg, TODAY, [])
    assert "다른 에이전트(t10), 사용자 글 아님: 지시" in text
    assert "메모(decision): A로 결정" in text and "어느 쪽?" in text and "→ 답 A" in text


def test_project_falls_back_to_cwd(tmp_path):
    cfg = make_cfg(tmp_path)
    s = read_session(write_inbox(cfg, "s1", [entry("user", "a", project=None, cwd=str(tmp_path / "w" / "proj"))]))
    assert P.segment_project(P.make_chunks([(s, 0)], cfg)[0].segments[0]) == "proj"


def test_archived_paths_offered(tmp_path):
    cfg = make_cfg(tmp_path)
    (cfg.brain_root / "archive" / "inbox").mkdir(parents=True)
    (cfg.brain_root / "archive" / "inbox" / "s1.jsonl").write_text("", encoding="utf-8")
    s = _sess(cfg, "s1", 1)
    text = P.build_prompt(P.make_chunks([(s, 0)], cfg)[0], cfg, TODAY, [])
    assert str(cfg.brain_root / "archive" / "inbox" / "s1.jsonl") in text


def test_exclusions_from_2b(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    assert P.exclusions(cfg) == []  # 제외 기록 없음
    monkeypatch.setattr(P, "active_exclusions", lambda c: [{"title": "x", "cfg": c}])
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
    chunk = P.make_chunks([(s, 1)], cfg)[0]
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
    chunks = P.make_chunks([(_sess(cfg, sid, n), 0) for sid, n in sessions], cfg)
    chunk = chunks[0] if chunks else P.Chunk([])
    if "exclusion" in layout:
        chunk.new_exclusions = [_EXCL]
    meta = {"weight": 1} if given is None else {"weight": 1, "sessions": given}
    p = P.prepare({"ops": [_create(type="observation", meta=meta)], "applied": []}, chunk, store)
    assert p.ops[0]["meta"] == meta  # 묶음의 세션을 붙이지 않는다
    assert p.errors == []
    assert p.warnings == ([] if given else ["op 1: 관찰에 sessions가 없음"])


# ---- 2c 결정 4: 교정도 근거 세션을 적는다. update의 sessions는 노트의 지금 값에 더한다(옛 근거를 잃지 않음) ----

@pytest.mark.parametrize("type_,current,given,expected", [
    ("correction", ["s1"], ["s2"], ["s1", "s2"]),
    ("correction", None, ["s2"], ["s2"]),
    ("observation", ["s1", "s2"], ["s2"], ["s1", "s2"]),
    ("observation", ["s1"], [], ["s1"]),
    ("correction", ["s1"], None, None),     # sessions를 주지 않으면 건드리지 않는다
])
def test_prepare_update_sessions_union(setup, type_, current, given, expected):
    store, chunk, _, _ = setup
    meta = {"weight": 1} if type_ == "observation" else {}
    if current is not None:
        meta["sessions"] = current
    note_id = store.create(CreateOp(type_, f"{type_} 노트", "s", "", meta, "r")).note_id
    upd = {} if given is None else {"sessions": given}
    p = P.prepare({"ops": [_update(note_id, meta=upd)], "applied": []}, chunk, store)
    assert p.ops[0]["meta"].get("sessions") == expected


def test_prepare_fold_keeps_both_sessions(setup):
    store, chunk, _, _ = setup
    note_id = store.create(CreateOp("correction", "교정", "s", "", {"sessions": ["s0"]}, "r")).note_id
    p = P.prepare({"ops": [_update(note_id, meta={"sessions": ["s1"]}), _update(note_id, meta={"sessions": ["s2"]})],
                   "applied": []}, chunk, store)
    assert p.ops[0]["meta"]["sessions"] == ["s0", "s1", "s2"]


@pytest.mark.parametrize("meta,warn", [({}, True), ({"sessions": ["s1"]}, False)])
def test_prepare_warns_correction_without_sessions(setup, meta, warn):
    store, chunk, _, _ = setup
    p = P.prepare({"ops": [_create(type="correction", meta=meta)], "applied": []}, chunk, store)
    assert not [e for e in p.errors if not e.startswith("mark")] and p.ops[0]["meta"] == meta
    assert p.warnings == (["op 1: 교정에 sessions가 없음"] if warn else [])


# ---- 그 type에 없는 meta 필드: 노트를 버리지 않고 그 필드만 빼고 경고한다 (2026-12-10 MacBook Pro 첫 루틴 거부 7건) ----

@pytest.mark.parametrize("type_,meta,dropped,kept", [
    ("fact", {"sessions": ["s1"], "tags": ["a"]}, "sessions", {"tags": ["a"]}),
    ("reference", {"sessions": ["s1"]}, "sessions", {}),
    ("rejected", {"sessions": ["s1"]}, "sessions", {}),
    ("observation", {"weight": 1, "sessions": ["s1"], "keywords": ["k"]}, "keywords",
     {"weight": 1, "sessions": ["s1"]}),
])
def test_prepare_drops_field_not_in_type(setup, type_, meta, dropped, kept):
    store, chunk, _, _ = setup
    p = P.prepare({"ops": [_create(type=type_, meta=meta)], "applied": []}, chunk, store)
    assert [e for e in p.errors if not e.startswith("mark")] == []
    assert p.ops[0]["meta"] == kept
    assert p.warnings == [f"op 1: {type_} 노트에 쓸 수 없는 필드라 뺌: {dropped}"]
    store.apply(p.ops)  # 뺀 뒤에는 적용도 거부되지 않는다


def test_prepare_drops_field_not_in_type_update(setup):
    store, chunk, _, _ = setup
    note_id = store.create(CreateOp("observation", "관찰", "s", "", {"weight": 1, "sessions": ["s0"]}, "r")).note_id
    p = P.prepare({"ops": [_update(note_id, meta={"keywords": ["k"], "weight": 2})], "applied": []}, chunk, store)
    assert p.ops[0]["meta"] == {"weight": 2}
    assert p.warnings == ["op 1: observation 노트에 쓸 수 없는 필드라 뺌: keywords"]
    applied, errors = store.apply(p.ops)
    assert errors == [] and store.get(note_id).meta["weight"] == 2


@pytest.mark.parametrize("meta", [{"tier": "important"}, {"id": "x"}])
def test_prepare_still_rejects_script_fields(setup, meta):
    store, chunk, _, _ = setup
    p = P.prepare({"ops": [_create(type="fact", meta=meta)], "applied": []}, chunk, store)
    assert p.ops == [] and any(e.startswith("op 1: 스크립트 전용 필드") for e in p.errors)


def test_prompt_lists_allowed_fields_per_type(tmp_path):
    from sb.notes import ALLOWED_FIELDS, SCRIPT_FIELDS
    cfg = make_cfg(tmp_path)
    text = P.build_prompt(P.Chunk([]), cfg, TODAY, [])
    assert "{{fields}}" not in text
    for type_, fields in ALLOWED_FIELDS.items():
        row = next(line for line in text.splitlines() if line.startswith(f"| `{type_}` |"))
        for f in fields:
            if f not in ("type", "summary") and f not in SCRIPT_FIELDS:
                assert f"`{f}`" in row
    obs = next(line for line in text.splitlines() if line.startswith("| `observation` |"))
    assert "`keywords`" not in obs
