from __future__ import annotations

import json
from pathlib import Path
import re
from datetime import datetime, timedelta, timezone

import pytest

from sb.frontmatter import parse
from sb.notes import OP_SCHEMA, CreateOp, NoteStore, OpError, UpdateOp, parse_op

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 7, 9, 30, tzinfo=KST)
RUN = "20261207T093000-mac-mini-seongmin"


def _w(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_scan(tmp_path):
    _w(tmp_path / "base" / "a.md", "---\nid: a\ntype: lesson\n---\n본문\n")
    _w(tmp_path / "important" / "b.md", "---\nid: b\n---\n")
    _w(tmp_path / "base" / "index.md", "# 단기기억\n")
    _w(tmp_path / "archive" / "versions" / "x" / "y.json", "{}")
    _w(tmp_path / "archive" / "versions" / "x" / "z.md", "---\nid: z\n---\n")
    _w(tmp_path / "archive" / "inbox" / "s.md", "---\nid: s\n---\n")
    _w(tmp_path / "archive" / "old.md", "---\nid: old\n---\n")
    _w(tmp_path / "base" / ".hidden" / "h.md", "---\nid: h\n---\n")
    _w(tmp_path / "topics" / "t.md", "---\nid: t\n---\n")
    store = NoteStore(tmp_path, RUN, NOW)
    ids = store.scan()
    assert set(ids) == {"a", "b", "old"} and store.problems == []
    n = store.get("a")
    assert n.path == tmp_path / "base" / "a.md" and n.meta["type"] == "lesson" and n.body == "본문\n"
    with pytest.raises(KeyError):
        store.get("zz")


def test_scan_problems(tmp_path):
    _w(tmp_path / "base" / "broken.md", "---\nsummary: a: b\n---\n")
    _w(tmp_path / "base" / "x1.md", "---\nid: dup\n---\n")
    _w(tmp_path / "important" / "x2.md", "---\nid: dup\n---\n")
    _w(tmp_path / "base" / "ok.md", "---\nid: ok\n---\n")
    store = NoteStore(tmp_path, RUN, NOW)
    ids = store.scan()
    assert set(ids) == {"ok"}  # 중복 id는 정본을 추측하지 않는다 (리뷰 4-2)
    assert store.duplicates == {"dup": [tmp_path / "base" / "x1.md", tmp_path / "important" / "x2.md"]}
    assert len(store.problems) == 2
    assert store.problems[0].startswith("base/broken.md: ") and store.problems[1].startswith("id dup 중복")


def test_names_excludes_versions(tmp_path):
    _w(tmp_path / "base" / "Alpha.md", "x")
    _w(tmp_path / "reports" / "2026-12-07.md", "x")
    _w(tmp_path / "archive" / "versions" / "n" / "Beta.md", "x")
    _w(tmp_path / ".obsidian" / "Gamma.md", "x")
    _w(tmp_path / "archive" / "Delta.md", "x")
    assert NoteStore(tmp_path, RUN, NOW).names() == {"alpha", "2026-12-07", "delta"}


@pytest.fixture
def brain(tmp_path):
    b = tmp_path / "brain"
    for d in ("base", "important", "projects", "archive"):
        (b / d).mkdir(parents=True)
    _w(b / "base" / "index.md", "# 단기기억\n")
    return b


@pytest.fixture
def store(brain):
    s = NoteStore(brain, RUN, NOW)
    s.scan()
    return s


def _lesson(title="결정은 되돌리기 쉬운 쪽", meta=None):
    return CreateOp("lesson", title, "되돌리기 쉬운 안을 먼저", "본문\n",
                    {"tags": ["결정"], "keywords": ["reversible"]} if meta is None else meta, "세션 x에서")


def _snapshot(brain):
    return {p.relative_to(brain).as_posix(): p.read_bytes() for p in brain.rglob("*") if p.is_file()}


def test_create_lesson(store, brain):
    a = store.create(_lesson())
    meta, body = parse((brain / a.path).read_text())
    assert a.path == "base/결정은 되돌리기 쉬운 쪽.md" and meta["tier"] == "base" and meta["created"] == "2026-12-07"
    assert re.fullmatch(r"20261207-[a-z0-9]{4}", a.note_id) and a.version is None
    assert meta["id"] == a.note_id and meta["type"] == "lesson" and meta["tags"] == ["결정"] and body == "본문\n"
    assert a.title == "결정은 되돌리기 쉬운 쪽" and a.type == "lesson" and a.action == "create"
    assert store.ids[a.note_id] == brain / a.path
    assert NoteStore(brain, RUN, NOW).scan().keys() == {a.note_id}


def test_create_name_collision(store, brain):
    store.create(_lesson())
    b = store.create(_lesson())
    assert b.path == "base/결정은 되돌리기 쉬운 쪽 (2).md"
    _w(brain / "important" / "Other.md", "x")
    c = store.create(_lesson(title="other"))
    assert c.path == "base/other (2).md"


def test_create_title_sanitized(store, brain):
    a = store.create(_lesson(title="../a/b: c"))
    assert a.path == "base/a b c.md" and (brain / "base" / "a b c.md").exists()
    long = store.create(_lesson(title="가" * 100 + "#^[]|"))
    assert long.path == "base/" + "가" * 80 + ".md"


def test_create_project(store, brain):
    op = CreateOp("project", "second-brain 작업 일지", "개인 지식 시스템", "## 현재 상태\n", {}, "r", "second-brain")
    a = store.create(op)
    assert a.path == "projects/second-brain.md"
    assert parse((brain / a.path).read_text())[0]["project"] == "second-brain"
    with pytest.raises(OpError):
        store.create(op)


def test_update_saves_version(store, brain):
    id_ = store.create(_lesson()).note_id
    path = brain / "base" / "결정은 되돌리기 쉬운 쪽.md"
    before_text = path.read_text()
    a = store.update(UpdateOp(id_, {"summary": "새 요약", "tags": None}, None, "보강"))
    v = json.loads((brain / a.version).read_text())
    assert v["content"] == before_text and v["path"] == a.path and v["note_id"] == id_ and v["action"] == "update"
    assert a.version == f"archive/versions/{id_}/{RUN}-1.json" and v["seq"] == 1 and v["run_id"] == RUN
    meta, body = parse(path.read_text())
    assert "tags" not in meta and meta["summary"] == "새 요약" and body == "본문\n"
    assert meta["modified"] == "2026-12-07"


def test_update_body(store, brain):
    id_ = store.create(_lesson()).note_id
    store.update(UpdateOp(id_, {}, "새 본문\n", "r"))
    assert parse((brain / "base" / "결정은 되돌리기 쉬운 쪽.md").read_text())[1] == "새 본문\n"


def test_update_unknown_id(store, brain):
    store.create(_lesson())
    before = _snapshot(brain)
    with pytest.raises(OpError):
        store.update(UpdateOp("20990101-zzzz", {"summary": "x"}, None, "r"))
    assert _snapshot(brain) == before


def test_update_field_not_allowed_for_type(store, brain):
    id_ = store.create(_lesson()).note_id
    before = _snapshot(brain)
    with pytest.raises(OpError):
        store.update(UpdateOp(id_, {"weight": 2}, None, "r"))  # observation 전용
    with pytest.raises(OpError):
        store.update(UpdateOp(id_, {"summary": None}, None, "r"))
    assert _snapshot(brain) == before


def test_move_tier_and_restore(store, brain):
    a = store.create(_lesson())
    original = (brain / a.path).read_text()
    m = store.move_tier(a.note_id, "important")
    assert m.path == "important/결정은 되돌리기 쉬운 쪽.md" and m.prev_path == a.path
    assert parse((brain / m.path).read_text())[0]["tier"] == "important" and not (brain / a.path).exists()
    r = store.restore(m.version)
    assert (brain / a.path).read_text() == original and not (brain / m.path).exists()
    assert r.path == a.path and r.prev_path == m.path and store.ids[a.note_id] == brain / a.path


def test_move_tier_rejects(store, brain):
    p = store.create(CreateOp("project", "t", "s", "", {}, "r", "proj")).note_id
    with pytest.raises(OpError):
        store.move_tier(p, "important")
    a = store.create(_lesson()).note_id
    with pytest.raises(OpError):
        store.move_tier(a, "base")
    with pytest.raises(OpError):
        store.move_tier(a, "archive")


def test_archive_sets_reason(store, brain):
    a = store.create(_lesson())
    r = store.archive(a.note_id, "제외")
    assert r.path == "archive/결정은 되돌리기 쉬운 쪽.md" and not (brain / a.path).exists()
    meta, _ = parse((brain / r.path).read_text())
    assert meta["archived_reason"] == "제외" and meta["archived_at"] == "2026-12-07" and meta["tier"] == "base"
    b = store.create(_lesson())
    r2 = store.archive(b.note_id, "대체")
    assert r2.path == "archive/결정은 되돌리기 쉬운 쪽 (2).md"


def test_archive_bad_reason(store, brain):
    a = store.create(_lesson())
    before = _snapshot(brain)
    with pytest.raises(OpError):
        store.archive(a.note_id, "그냥")
    assert _snapshot(brain) == before


def test_restore_update(store, brain):
    a = store.create(_lesson())
    path = brain / a.path
    original = path.read_text()
    u = store.update(UpdateOp(a.note_id, {"summary": "바뀜"}, "바뀐 본문\n", "r"))
    changed = path.read_text()
    r = store.restore(u.version)
    assert path.read_text() == original
    assert json.loads((brain / r.version).read_text())["content"] == changed


def test_restore_refuses_other_note_at_path(store, brain):
    a = store.create(_lesson())
    m = store.move_tier(a.note_id, "important")
    _w(brain / a.path, "---\nid: someone-else\n---\n")
    with pytest.raises(OpError):
        store.restore(m.version)
    assert (brain / m.path).exists()


def test_two_updates_same_run_seq(store, brain):
    id_ = store.create(_lesson()).note_id
    v1 = store.update(UpdateOp(id_, {"summary": "1"}, None, "r")).version
    v2 = store.update(UpdateOp(id_, {"summary": "2"}, None, "r")).version
    assert v1.endswith(f"{RUN}-1.json") and v2.endswith(f"{RUN}-2.json")
    other = NoteStore(brain, RUN, NOW)
    v3 = other.update(UpdateOp(id_, {"summary": "3"}, None, "r")).version
    assert v3.endswith(f"{RUN}-3.json")


def test_versions_not_scanned_as_notes(store, brain):
    id_ = store.create(_lesson()).note_id
    store.update(UpdateOp(id_, {"summary": "1"}, None, "r"))
    s = NoteStore(brain, RUN, NOW)
    assert set(s.scan()) == {id_} and s.problems == []


@pytest.mark.parametrize("bad", [
    {"op": "create", "type": "lesson", "title": "t", "summary": "s", "body": "", "meta": {"id": "x"}, "reason": "r"},
    {"op": "create", "type": "diary", "title": "t", "summary": "s", "body": "", "meta": {}, "reason": "r"},
    {"op": "create", "type": "lesson", "title": " ", "summary": "s", "body": "", "meta": {}, "reason": "r"},
    {"op": "create", "type": "lesson", "title": "../", "summary": "s", "body": "", "meta": {}, "reason": "r"},
    {"op": "create", "type": "lesson", "title": "t", "summary": " ", "body": "", "meta": {}, "reason": "r"},
    {"op": "create", "type": "lesson", "title": "t", "summary": "s", "body": "", "meta": {"weight": 1}, "reason": "r"},
    {"op": "create", "type": "lesson", "title": "t", "summary": "s", "body": "", "meta": {"tags": {"a": 1}}, "reason": "r"},
    {"op": "create", "type": "lesson", "title": "t", "summary": "s", "body": "", "meta": {}, "reason": "r", "x": 1},
    {"op": "create", "type": "project", "title": "t", "summary": "s", "body": "", "meta": {}, "reason": "r"},
    {"op": "update", "id": "x", "meta": {"tier": "important"}, "body": None, "reason": "r"},
    {"op": "update", "id": "x", "meta": {"type": "fact"}, "body": None, "reason": "r"},
    {"op": "update", "id": "", "meta": {}, "body": None, "reason": "r"},
    {"op": "update", "id": "x", "meta": {}, "body": 3, "reason": "r"},
    {"op": "delete", "id": "x"}, "not a dict"])
def test_parse_op_rejects(bad):
    with pytest.raises(OpError):
        parse_op(bad)


def test_parse_op_ok():
    c = parse_op({"op": "create", "type": "observation", "title": "t", "summary": "s", "body": "b",
                  "meta": {"weight": 2, "kind": "성향"}, "reason": "r"})
    assert isinstance(c, CreateOp) and c.meta == {"weight": 2, "kind": "성향"}
    u = parse_op({"op": "update", "id": "x", "meta": {"tags": None}, "body": None, "reason": "r"})
    assert isinstance(u, UpdateOp) and u.meta == {"tags": None}


def test_apply_continues_after_error(store, brain):
    good = {"op": "create", "type": "lesson", "title": "A", "summary": "s", "body": "", "meta": {}, "reason": "r"}
    applied, errors = store.apply([good, {"op": "update", "id": "nope", "meta": {}, "body": None, "reason": "r"},
                                   {**good, "title": "B"}, {"op": "create"}])
    assert [a.path for a in applied] == ["base/A.md", "base/B.md"]
    assert len(errors) == 2 and errors[0].startswith("2: ") and errors[1].startswith("4: ")


def test_op_schema_is_json():
    text = json.dumps(OP_SCHEMA)
    branches = OP_SCHEMA.get("oneOf") or OP_SCHEMA.get("anyOf")
    assert {b["properties"]["op"]["enum"][0] for b in branches} == {"create", "update"} and text


@pytest.mark.parametrize("op", ["move_tier", "archive"])
def test_move_failure_keeps_note(store, brain, monkeypatch, op):
    """리뷰 1-7: 옮기기가 실패하면 원래 파일의 tier·보관 표시가 바뀌지 않는다."""
    import sb.notes
    a = store.create(_lesson())
    original = (brain / a.path).read_text()

    def broken(src, dst):
        raise OSError("옮기지 못함")
    monkeypatch.setattr(sb.notes, "move", broken)
    with pytest.raises(OSError):
        store.move_tier(a.note_id, "important") if op == "move_tier" else store.archive(a.note_id, "제외")
    assert (brain / a.path).read_text() == original and store.ids[a.note_id] == brain / a.path


@pytest.mark.parametrize("op", ["move_tier", "archive"])
def test_write_failure_after_move_moves_back(store, brain, monkeypatch, op):
    import sb.notes
    a = store.create(_lesson())
    original = (brain / a.path).read_text()

    real = sb.notes.atomic_write_text

    def broken(path, text):
        if str(path).endswith(".md"):  # 보관본(json)은 쓰고, 노트 쓰기만 실패
            raise OSError("쓰지 못함")
        real(path, text)
    monkeypatch.setattr(sb.notes, "atomic_write_text", broken)
    with pytest.raises(OSError):
        store.move_tier(a.note_id, "important") if op == "move_tier" else store.archive(a.note_id, "제외")
    assert (brain / a.path).read_text() == original
    assert not (brain / "important" / (brain / a.path).name).exists() and not list((brain / "archive").glob("*.md"))


def test_move_tier_keeps_subfolder(store, brain):
    """리뷰 2-8: 하위 폴더 노트를 옮겨도 하위 경로를 유지한다."""
    (brain / "base" / "swift").mkdir(parents=True, exist_ok=True)
    (brain / "base" / "swift" / "옵셔널.md").write_text("---\nid: 20261201-sw01\ntype: lesson\ntier: base\nsummary: s\n---\n\n본문\n")
    store.scan()
    m = store.move_tier("20261201-sw01", "important")
    assert m.path == "important/swift/옵셔널.md" and (brain / m.path).exists()
    with pytest.raises(OpError):
        store.move_tier("20261201-sw01", "important")



def test_non_finite_float_rejected():
    """리뷰 3-8: inf·nan은 parse_op에서 OpError다(쓰기 단계의 ValueError로 남은 op를 버리지 않게)."""
    for v in (float("inf"), float("nan")):
        with pytest.raises(OpError):
            parse_op({"op": "create", "type": "observation", "title": "t", "summary": "s", "body": "",
                      "meta": {"weight": v}, "reason": "r"})


def test_apply_stops_on_write_error_keeping_applied(store, brain, monkeypatch):
    """리뷰 3-8: 쓰기 OSError면 남은 op는 하지 않고, 이미 적용한 것은 ApplyAborted로 돌려준다."""
    import sb.notes
    from sb.notes import ApplyAborted
    real = sb.notes.atomic_write_text
    calls = []

    def flaky(path, text):
        if str(path).endswith(".md"):
            calls.append(path)
            if len(calls) == 2:
                raise OSError("디스크 가득")
        real(path, text)
    monkeypatch.setattr(sb.notes, "atomic_write_text", flaky)
    ops = [{"op": "create", "type": "lesson", "title": f"t{i}", "summary": "s", "body": "", "meta": {},
            "reason": "r"} for i in range(3)]
    with pytest.raises(ApplyAborted) as e:
        store.apply(ops)
    assert [a.title for a in e.value.applied] == ["t0"] and e.value.errors[0].startswith("2: OSError")
    assert len(calls) == 2


# ---- 리뷰 4-4 불변식: 노트를 쓰는 모든 길이 같은 dump 경로를 거친다 ----

@pytest.mark.parametrize("action", ["create", "update", "move_tier", "archive"])
def test_every_note_write_goes_through_dump_op(store, brain, monkeypatch, action):
    """dump가 ValueError를 내면 어느 변경이든 OpError이고, 저장소는 그대로다."""
    import sb.notes
    a = store.create(_lesson())
    before = _snapshot(brain)

    def broken(meta, body):
        raise ValueError("쓸 수 없는 값")
    monkeypatch.setattr(sb.notes, "dump", broken)
    run = {"create": lambda: store.create(_lesson("다른 제목")),
           "update": lambda: store.update(UpdateOp(a.note_id, {"summary": "새"}, None, "r")),
           "move_tier": lambda: store.move_tier(a.note_id, "important"),
           "archive": lambda: store.archive(a.note_id, "제외")}[action]
    with pytest.raises(OpError):
        run()
    assert _snapshot(brain) == before



# ---- 리뷰 4-6 불변식: LLM이 정하는 모든 필드(최상위 포함)는 같은 검사 하나를 거친다 ----

from sb.notes import ALLOWED_FIELDS, SCRIPT_FIELDS, TYPES  # noqa: E402

_SAMPLE = {"tags": ["x"], "supersedes": ["y"], "keywords": ["k"], "source": "s", "pinned": True, "kind": "k",
           "project": "proj", "sessions": ["s1"], "signals": ["g"], "explicit": True, "supports": ["n"],
           "weight": 0.5, "evidence": ["e"], "counter_evidence": ["c"], "confidence": 0.7,
           **{f: "x" for f in SCRIPT_FIELDS}, "unknown_field": "u"}


def _create_obj(note_type, field, value):
    obj = {"op": "create", "type": note_type, "title": f"t {field}", "summary": "s", "body": "", "meta": {},
           "reason": "r"}
    if note_type == "project":
        obj["project"] = "proj"
    if field == "project":
        obj["project"] = value  # 최상위 project도 같은 검사를 받는다
    else:
        obj["meta"] = {field: value}
    return obj


@pytest.mark.parametrize("note_type", TYPES)
def test_create_field_table(tmp_path, note_type):
    """모든 type × 모든 필드: parse_op와 NoteStore.create가 같은 결과(허용 목록에 있을 때만 받음)를 낸다."""
    for field, value in _SAMPLE.items():
        expected = field in ALLOWED_FIELDS[note_type] and field not in SCRIPT_FIELDS
        obj = _create_obj(note_type, field, value)
        try:
            op = parse_op(obj)
            parsed = True
        except OpError:
            parsed = False
        assert parsed == expected, (note_type, field)
        direct = CreateOp(note_type, obj["title"], "s", "", obj["meta"], "r", obj.get("project"))
        store = NoteStore(tmp_path / f"b-{note_type}-{field}", "run", NOW)
        try:
            a = store.create(direct)
            created = True
        except OpError:
            created = False
        assert created == expected, (note_type, field)
        if created:
            meta = parse((store.root / a.path).read_text())[0]
            extra = set(meta) - set(SCRIPT_FIELDS) - set(ALLOWED_FIELDS[note_type])
            assert not extra, (note_type, field, extra)  # 최종 meta에 허용 밖 필드가 없다


@pytest.mark.parametrize("note_type", [t for t in TYPES if t != "project"])
def test_update_field_table(tmp_path, note_type):
    store = NoteStore(tmp_path / "b", "run", NOW)
    a = store.create(CreateOp(note_type, "t", "s", "", {}, "r", None))
    for field, value in _SAMPLE.items():
        expected = field in ALLOWED_FIELDS[note_type] and field not in SCRIPT_FIELDS and field != "type"
        try:
            store.update(UpdateOp(a.note_id, {field: value}, None, "r"))
            ok = True
        except OpError:
            ok = False
        assert ok == expected, (note_type, field)


# ---- 리뷰 4-2 불변식: id의 정본은 충돌 사본이 아닌 후보가 꼭 하나일 때만 있고, 아니면 어떤 변경도 하지 않는다 ----

def _note(note_id, title="t"):
    return f"---\nid: {note_id}\ntype: lesson\ntier: base\nsummary: {title}\n---\n\n본문\n"


@pytest.mark.parametrize("layout,canonical", [
    ({"base/a.md": "n1"}, "base/a.md"),
    ({"base/a.md": "n1", "base/a 2.md": "n1"}, "base/a.md"),            # iCloud 사본
    ({"base/a 2.md": "n1", "base/a.md": "n1"}, "base/a.md"),            # 정렬 순서와 무관
    ({"base/a 2.md": "n1"}, "base/a 2.md"),                             # 원본이 없으면 정상 이름
    ({"base/a.md": "n1", "base/Conflict_a.md": "n1"}, "base/a.md"),     # WORKS 사본
    ({"base/a.md": "n1", "important/a.md": "n1"}, None),                # 계층 두 곳 → 중복
    ({"base/a.md": "n1", "archive/a.md": "n1"}, None),                  # 보관본과 겹침 → 중복
    ({"base/a.md": "n1", "base/b.md": "n1", "base/a 2.md": "n1"}, None),
])
def test_canonical_note_table(tmp_path, layout, canonical):
    for rel, note_id in layout.items():
        _w(tmp_path / rel, _note(note_id))
    store = NoteStore(tmp_path, RUN, NOW)
    store.scan()
    before = _snapshot(tmp_path)
    ops = [lambda: store.update(UpdateOp("n1", {"summary": "새"}, None, "r")),
           lambda: store.move_tier("n1", "important"),
           lambda: store.archive("n1", "제외")]
    if canonical is None:
        assert "n1" not in store.ids and "n1" in store.duplicates
        for op in ops:
            with pytest.raises(OpError, match="중복 id"):
                op()
        with pytest.raises(OpError, match="중복 id"):
            store.get("n1")
        assert _snapshot(tmp_path) == before
        return
    assert store.ids["n1"] == tmp_path / canonical
    copies = {rel for rel in layout if rel != canonical}
    applied = store.update(UpdateOp("n1", {"summary": "새"}, None, "r"))
    assert applied.path == canonical
    after = _snapshot(tmp_path)
    for rel in copies:  # 사본은 손대지 않는다
        assert after[rel] == before[rel]


def test_archived_note_not_updated(store, brain):
    a = store.create(_lesson())
    store.archive(a.note_id, "제외")
    with pytest.raises(OpError, match="보관된"):
        store.update(UpdateOp(a.note_id, {"summary": "x"}, None, "r"))


# ---- 리뷰 5-1 불변식: 고유한 id를 가진 노트는 이름 때문에 정본에서 빠지지 않는다 ----

import random  # noqa: E402

from sb.conflicts import looks_like_copy  # noqa: E402


_BROKEN = "---\na: [x\n---\n"  # 읽지 못하는 노트


# 배치 → (정본에서 빠진 사본, 고치지 않는 id, 보고 {경로: 종류})
@pytest.mark.parametrize("layout,excluded,refused,reported", [
    ({"base/Python.md": "n1", "base/Python 3.md": "n2"}, set(), set(), {"base/Python 3.md": "의심"}),
    ({"projects/iOS.md": "n1", "projects/iOS 17.md": "n2"}, set(), set(), {"projects/iOS 17.md": "의심"}),
    ({"base/Conflict_plan.md": "n1"}, set(), set(), {"base/Conflict_plan.md": "의심"}),
    ({"base/X.md": "n1", "base/X 2.md": "n2"}, set(), set(), {"base/X 2.md": "의심"}),   # 6-2: 두 기기가 같은 제목
    ({"base/a.md": "n1", "base/a 2.md": "n1"}, {"base/a 2.md"}, set(), {"base/a 2.md": "사본"}),
    ({"base/a.md": "n1", "base/Conflict_a.md": "n1"}, {"base/Conflict_a.md"}, set(), {"base/Conflict_a.md": "사본"}),
    ({"base/a.md": None, "base/a 2.md": None}, set(), set(), {"base/a 2.md": "사본"}),   # carryover nit 3: id 없음
    ({"base/a.md": "BROKEN", "base/a 2.md": "n1"}, set(), {"n1"}, {"base/a 2.md": "의심"}),  # 6-3: 원본을 못 읽음
    ({"base/Python 3.md": "n1"}, set(), set(), {}),                                      # 원본 이름이 없음
    # carryover important 1: WORKS 사본은 원본 이름을 모르므로 같은 폴더에 읽지 못한 파일이 있으면 고치지 않는다
    ({"base/b.md": "BROKEN", "base/Conflict_b.md": "n1"}, set(), {"n1"}, {"base/Conflict_b.md": "의심"}),
    ({"base/x.md": "BROKEN", "base/Conflict_b.md": "n1"}, set(), {"n1"}, {"base/Conflict_b.md": "의심"}),
    ({"projects/x.md": "BROKEN", "base/Conflict_b.md": "n1"}, set(), set(), {"base/Conflict_b.md": "의심"}),
    ({"base/b.md": "n2", "base/Conflict_b.md": "n1"}, set(), set(), {"base/Conflict_b.md": "의심"}),
])
def test_conflict_rules_table(tmp_path, layout, excluded, refused, reported):
    from sb.routine import find_conflicts
    for rel, note_id in layout.items():
        _w(tmp_path / rel, _BROKEN if note_id == "BROKEN" else _note(note_id) if note_id else "frontmatter 없음\n")
    store = NoteStore(tmp_path, RUN, NOW)
    store.scan()
    assert {store.rel(p) for p in store.conflict_copies} == excluded
    assert set(store.duplicates) == refused
    for note_id in refused:
        with pytest.raises(OpError):
            store.update(UpdateOp(note_id, {"summary": "새"}, None, "r"))
    assert dict(find_conflicts(tmp_path, store)) == reported
    assert dict(find_conflicts(tmp_path)) == reported


_POOL = ["a", "a 2", "a 3", "b", "Conflict_b", "Python", "Python 3", "iOS 17", "c (2)", "Untitled 1"]


def test_conflict_invariants_random(tmp_path):
    """무작위 배치 400개에서 불변식을 본다 (리뷰 6-2·3).
    - 사본 모양 이름은 짝 원본이 있으면 늘 보고된다(WORKS 이름은 늘).
    - 정본에서 빠지는 것(conflict_copies, 또는 고치지 않는 id)은 id가 겹치거나 원본 id를 알 수 없을 때뿐이다.
    - 고유한 id는 원본을 못 읽은 사본 모양 파일이 아니면 늘 ids에 있다."""
    from sb.conflicts import looks_like_copy, original_candidates
    from sb.routine import find_conflicts
    rng = random.Random(6)
    for k in range(400):
        root = tmp_path / str(k)
        layout = {}
        for _ in range(rng.randint(1, 6)):
            rel = f"{rng.choice(['base', 'important', 'projects'])}/{rng.choice(_POOL)}.md"
            layout[rel] = rng.choice(["n1", "n2", "n3", "n4", None, "BROKEN"])
        for rel, note_id in layout.items():
            _w(root / rel, _BROKEN if note_id == "BROKEN" else _note(note_id) if note_id else "글만\n")
        store = NoteStore(root, RUN, NOW)
        store.scan()
        reported = dict(find_conflicts(root, store))
        ids = [i for i in layout.values() if i not in (None, "BROKEN")]
        folders: dict = {}
        for rel in layout:
            folders.setdefault(rel.rsplit("/", 1)[0], set()).add(rel.rsplit("/", 1)[1])
        for rel, note_id in layout.items():
            folder, name = rel.rsplit("/", 1)
            shaped = looks_like_copy(name, folders[folder])
            assert (rel in reported) == shaped, (layout, rel)
            orig_unknown = any(layout[f"{folder}/{c.name}"] == "BROKEN"
                               for c in original_candidates(Path(rel), folders[folder]))
            if rel in {store.rel(p) for p in store.conflict_copies}:
                assert note_id not in (None, "BROKEN") and ids.count(note_id) > 1, layout
            if note_id not in (None, "BROKEN") and note_id in store.duplicates:
                same = [r for r, i in layout.items() if i == note_id]
                unknown = any(looks_like_copy(r.rsplit("/", 1)[1], folders[r.rsplit("/", 1)[0]])
                              and any(layout[f"{r.rsplit('/', 1)[0]}/{c.name}"] == "BROKEN"
                                      for c in original_candidates(Path(r), folders[r.rsplit("/", 1)[0]]))
                              for r in same)
                assert len(same) > 1 or unknown, layout
            if note_id not in (None, "BROKEN") and ids.count(note_id) == 1 and not (shaped and orig_unknown):
                assert note_id in store.ids, (layout, rel)


@pytest.mark.parametrize("existing,title,project", [
    ("base/Python.md", "Python 3", None),
    ("base/a.md", "a 2", None),
    (None, "Conflict_plan", None),
])
def test_create_never_makes_copy_shaped_name(tmp_path, existing, title, project):
    if existing:
        _w(tmp_path / existing, _note("old"))
    store = NoteStore(tmp_path, RUN, NOW)
    if project:
        a = store.create(CreateOp("project", project, "s", "", {}, "r", project))
    else:
        a = store.create(CreateOp("lesson", title, "s", "", {}, "r", None))
    path = tmp_path / a.path
    assert not looks_like_copy(path.name, {p.name for p in path.parent.iterdir()}), a.path
    again = NoteStore(tmp_path, RUN, NOW)
    again.scan()
    assert again.ids[a.note_id] == path


# ---- 리뷰 5-2 불변식: LLM이 보낸 선택 필드의 빈 값은 "값 없음"이고, 그것만으로 op를 거부하지 않는다 ----

from sb.notes import _ALL_FIELDS  # noqa: E402

_BLANKS = ["", "   ", "\n"]
_OPTIONAL = [f for f in _ALL_FIELDS if f not in ("type", "summary")] + ["unknown_field"]


@pytest.mark.parametrize("note_type", TYPES)
def test_blank_values_mean_absent_on_create(tmp_path, note_type):
    """모든 type × 모든 선택 필드(최상위 project, meta 키, 모르는 키) × 빈 값: 받아들이고, 그 키를 두지 않는다."""
    cases = [(f, b) for f in ["top:project"] + _OPTIONAL for b in _BLANKS]
    for i, (field, blank) in enumerate(cases):
        obj = {"op": "create", "type": note_type, "title": f"t{i}", "summary": "s", "body": "", "meta": {},
               "reason": "r", "project": "proj" if note_type == "project" else None}
        if field == "top:project":
            if note_type == "project":
                continue  # project 노트는 project 이름이 필수
            obj["project"] = blank
        else:
            obj["meta"] = {field: blank}
        store = NoteStore(tmp_path / f"{note_type}-{i}", RUN, NOW)
        a = store.create(parse_op(obj))
        meta = parse((store.root / a.path).read_text())[0]
        key = field.split(":")[-1]
        if note_type == "project" and key == "project":
            assert meta["project"] == "proj"
        else:
            assert key not in meta, (note_type, field)


def test_blank_list_items_dropped(store, brain):
    op = parse_op({"op": "create", "type": "lesson", "title": "t", "summary": "s", "body": "", "reason": "r",
                   "meta": {"tags": ["", "x", "  "]}})
    assert op.meta["tags"] == ["x"]


@pytest.mark.parametrize("note_type", [t for t in TYPES if t != "project"])
def test_blank_values_mean_delete_on_update(tmp_path, note_type):
    store = NoteStore(tmp_path / "b", "run", NOW)
    a = store.create(CreateOp(note_type, "t", "s", "", {}, "r", None))
    for field in _OPTIONAL:
        for blank in _BLANKS:
            op = parse_op({"op": "update", "id": a.note_id, "meta": {field: blank}, "body": None, "reason": "r"})
            store.update(op)  # 빈 값 하나로 거부하지 않는다
            assert field not in parse((store.root / a.path).read_text())[0]


@pytest.mark.parametrize("note_type", [t for t in TYPES if "project" not in ALLOWED_FIELDS[t]])
def test_real_project_still_rejected(note_type):
    """값이 있는 project는 허용하지 않는 type에서 여전히 거부한다 (리뷰 4-6 유지)."""
    with pytest.raises(OpError):
        parse_op({"op": "create", "type": note_type, "title": "t", "summary": "s", "body": "", "meta": {},
                  "reason": "r", "project": "p"})


@pytest.mark.parametrize("field", ["title", "summary"])
def test_required_blank_still_rejected(field):
    obj = {"op": "create", "type": "lesson", "title": "t", "summary": "s", "body": "", "meta": {}, "reason": "r"}
    obj[field] = "  "
    with pytest.raises(OpError):
        parse_op(obj)


def test_schema_tells_where_project_goes():
    create = OP_SCHEMA["anyOf"][0]["properties"]["project"]
    assert "project·observation" in create["description"]


# ---- 리뷰 6-4 불변식: 작업 일지 경로는 project_log_path 하나가 정하고, 이름을 바꾸지 않는다 ----

@pytest.mark.parametrize("project", ["second-brain", "iOS 17", "Conflict_x", "a:b", "x 2", "  dots..  "])
def test_project_log_path_same_everywhere(tmp_path, monkeypatch, project):
    from sb import session_start
    from sb.config import Config
    from sb.notes import project_log_path
    _w(tmp_path / "projects" / "iOS.md", _note("old"))
    _w(tmp_path / "projects" / "x.md", _note("old2"))
    expected = project_log_path(tmp_path, project)
    store = NoteStore(tmp_path, RUN, NOW)
    a = store.create(CreateOp("project", project, "s", "", {}, "r", project))
    assert tmp_path / a.path == expected  # 쓰는 쪽
    seen = []
    monkeypatch.setattr(session_start, "project_name", lambda cwd: project)
    monkeypatch.setattr(session_start, "read_sources", lambda root, paths, budget: seen.extend(paths) or {})
    try:
        session_start.build_context(Config("personal", "d", tmp_path, None), tmp_path, False,
                                    sb_home=tmp_path / "sbh")
    except Exception:
        pass  # 읽은 경로만 본다
    assert expected in seen  # 읽는 쪽(SessionStart hook)
    again = NoteStore(tmp_path, RUN, NOW)
    again.scan()
    assert again.ids[a.note_id] == expected  # 사본 모양 이름이어도 고유한 id면 정본



# ---- 리뷰 6-5 불변식: sb는 사용자가 쓴 frontmatter의 타입을 바꿔 쓰지 않는다 ----

_LITERAL_SHAPES = ["tags:\n  - [a, b]", "related: [[노트]]", "meta: {a: 1}", "tags:\n  - {a: 1}\n  - x"]


@pytest.mark.parametrize("shape", _LITERAL_SHAPES)
def test_literal_frontmatter_note_is_read_only(tmp_path, shape):
    _w(tmp_path / "base" / "n.md", f"---\nid: n1\ntype: lesson\ntier: base\nsummary: s\n{shape}\n---\n\n본문\n")
    store = NoteStore(tmp_path, RUN, NOW)
    store.scan()
    assert "n1" in store.ids and store.get("n1").body == "본문\n"  # 읽기는 된다
    before = _snapshot(tmp_path)
    for op in (lambda: store.update(UpdateOp("n1", {"summary": "새"}, None, "r")),
               lambda: store.move_tier("n1", "important"),
               lambda: store.archive("n1", "제외")):
        with pytest.raises(OpError, match="지원 밖 frontmatter"):
            op()
    assert _snapshot(tmp_path) == before
    assert sum("지원 밖 frontmatter" in p for p in store.problems) == 3


def test_quoted_flow_text_is_writable(tmp_path):
    """따옴표로 쓴 글(`"[[노트]]"`)은 그냥 글이라 고칠 수 있고 그대로 남는다."""
    _w(tmp_path / "base" / "n.md", '---\nid: n1\ntype: lesson\ntier: base\nsummary: s\nrelated: "[[노트]]"\n---\n\n본문\n')
    store = NoteStore(tmp_path, RUN, NOW)
    store.update(UpdateOp("n1", {"summary": "새"}, None, "r"))
    assert 'related: "[[노트]]"' in (tmp_path / "base" / "n.md").read_text()


# ---- 리뷰 6-8·9 불변식: create와 update는 값 없는 특수 필드를 같게 다루고, 필수 필드는 비울 수 없다 ----

from sb.notes import REQUIRED_FIELDS  # noqa: E402

_EMPTY = [None, "", "   "]


@pytest.mark.parametrize("note_type", TYPES)
def test_special_fields_empty_rejected_on_create_and_update(tmp_path, note_type):
    store = NoteStore(tmp_path / "b", "run", NOW)
    a = store.create(CreateOp(note_type, "t", "s", "", {}, "r", "proj" if note_type == "project" else None))
    special = list(SCRIPT_FIELDS) + list(REQUIRED_FIELDS[note_type])
    for field in special:
        for k, empty in enumerate(_EMPTY):
            create = {"op": "create", "type": note_type, "title": "u", "summary": "s", "body": "", "reason": "r",
                      "meta": {field: empty}, "project": f"proj-{field}-{k}" if note_type == "project" else None}
            if field == "project":  # 작업 일지의 project는 최상위에서 온다: 거기를 비운다
                create["meta"], create["project"] = {}, empty
            if field in ("type", "summary"):
                # carryover important 2: meta의 빈 type·summary는 "값 없음"이라 최상위 값(필수)이 그대로 쓰인다
                made = store.create(parse_op(create))
                got = parse((store.root / made.path).read_text())[0]
                assert got["type"] == note_type and got["summary"] == "s"
            else:
                with pytest.raises(OpError):
                    store.create(parse_op(create))
            update = {"op": "update", "id": a.note_id, "meta": {field: empty}, "body": None, "reason": "r"}
            with pytest.raises(OpError):
                store.update(parse_op(update))
    meta = parse((store.root / a.path).read_text())[0]
    for field in REQUIRED_FIELDS[note_type]:
        assert meta.get(field) not in (None, ""), (note_type, field)


@pytest.mark.parametrize("value", [None, "", "  ", "..", "/"])
def test_project_log_keeps_project(tmp_path, value):
    """작업 일지의 project는 경로가 되므로 지우거나 비우거나 파일 이름으로 쓸 수 없는 값으로 바꿀 수 없다."""
    store = NoteStore(tmp_path, RUN, NOW)
    a = store.create(CreateOp("project", "p", "s", "", {}, "r", "proj"))
    with pytest.raises(OpError, match="필수 필드 project"):
        store.update(UpdateOp(a.note_id, {"project": value}, None, "r"))
    with pytest.raises(OpError):
        store.create(CreateOp("project", "q", "s", "", {}, "r", value))


# ---- carryover important 2 불변식: create meta의 None은 "값 없음"이라 최상위 값을 덮지 않고 op를 거부하지 않는다 ----

@pytest.mark.parametrize("meta,ok", [
    ({"summary": None}, True),
    ({"type": None}, True),
    ({"summary": None, "type": None, "tags": None}, True),
    ({"summary": None, "tags": ["a"]}, True),
    ({"summary": "다른 요약"}, False),
    ({"type": "fact"}, False),
])
def test_create_meta_none_does_not_override(store, brain, meta, ok):
    op = CreateOp("lesson", "제목", "최상위 요약", "본문\n", meta, "r")
    if not ok:
        with pytest.raises(OpError, match="최상위"):
            store.create(op)
        return
    a = store.create(op)
    got, _ = parse((brain / a.path).read_text())
    assert got["summary"] == "최상위 요약" and got["type"] == "lesson"
    raw = {"op": "create", "type": "lesson", "title": "제목2", "summary": "최상위 요약", "body": "",
           "meta": meta, "reason": "r", "project": None}
    assert parse_op(raw).summary == "최상위 요약"  # parse_op도 같은 규칙


# ---- carryover nit 5 불변식: sanitize_title은 멱등이라 작업 일지 경로가 쓰는 쪽과 읽는 쪽에서 같다 ----

from sb.notes import project_log_path, sanitize_title  # noqa: E402

_NAMES = [". . x", "x .", "  .a. ", "a" * 79 + ". b", "a" * 78 + " .. b", "Conflict_a", "../a/b", "..", "a:b", "ok"]


@pytest.mark.parametrize("name", _NAMES)
def test_sanitize_title_idempotent(name):
    once = sanitize_title(name)
    assert sanitize_title(once) == once
    assert not once.startswith((" ", ".")) and not once.endswith((" ", ".")) and len(once) <= 80


@pytest.mark.parametrize("name", [n for n in _NAMES if sanitize_title(n)])
def test_project_log_path_same_for_create_and_hook(store, brain, name):
    a = store.create(CreateOp("project", "일지", "s", "", {}, "r", name))
    assert brain / a.path == project_log_path(brain, name)  # hook은 원래 이름을 넘긴다


# ---- 2a D1: 새 노트 id를 미리 정해 두고 그 id로 만든다 ----

def test_reserve_id_unique(store, brain):
    existing = store.create(_lesson()).note_id
    got = {store.reserve_id() for _ in range(500)}
    assert len(got) == 500 and existing not in got
    assert all(re.fullmatch(r"20261207-[a-z0-9]{4}", i) for i in got)
    assert store.create(_lesson(title="other")).note_id not in got  # 예약한 id는 새로 뽑지 않는다
    assert _snapshot(brain).keys() == {"base/index.md", f"base/결정은 되돌리기 쉬운 쪽.md", "base/other.md"}


def test_create_with_note_id(store, brain):
    note_id = store.reserve_id()
    a = store.create(_lesson(), note_id=note_id)
    assert a.note_id == note_id and store.ids[note_id] == brain / a.path
    assert parse((brain / a.path).read_text())[0]["id"] == note_id


def test_create_with_existing_id_rejected(store, brain):
    a = store.create(_lesson())
    before = _snapshot(brain)
    with pytest.raises(OpError, match="이미 있는 노트 id"):
        store.create(_lesson(title="다른"), note_id=a.note_id)
    assert _snapshot(brain) == before


def test_correction_accepts_sessions(store):
    """2c 결정 4: 교정에는 근거 세션(sessions)을 적을 수 있다. 다른 일반 type은 여전히 거부한다."""
    a = store.create(CreateOp("correction", "su로 안내", "s", "", {"sessions": ["s1"]}, "r"))
    store.update(UpdateOp(a.note_id, {"sessions": ["s1", "s2"]}, None, "r"))
    assert store.get(a.note_id).meta["sessions"] == ["s1", "s2"]
    with pytest.raises(OpError):
        store.create(CreateOp("lesson", "x", "s", "", {"sessions": ["s1"]}, "r"))
