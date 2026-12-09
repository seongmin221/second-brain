from __future__ import annotations

import json

import pytest

from extract_util import NOW, RUN, entry, make_cfg, write_inbox
from sb.extract import journal as J
from sb.extract.prompt import Prepared, make_chunks
from sb.extract.sessions import read_session
from sb.notes import ApplyAborted, CreateOp, NoteStore


def _snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def env(tmp_path):
    cfg = make_cfg(tmp_path)
    store = NoteStore(cfg.brain_root, RUN, NOW)
    store.scan()
    old = store.create(CreateOp("lesson", "있는 노트", "요약", "옛 본문\n", {}, "r")).note_id
    store = NoteStore(cfg.brain_root, RUN, NOW)
    store.scan()
    chunk = make_chunks([(read_session(write_inbox(cfg, "s1", [entry("user", "a")])), 0)], cfg)[0]
    return cfg, store, old, chunk


def _ops(old):
    return [
        {"op": "create", "type": "lesson", "title": "새 노트", "summary": "s", "body": "b\n", "meta": {},
         "reason": "만듦", "project": None},
        {"op": "update", "id": old, "meta": {"tags": ["t"]}, "body": "새 본문\n", "reason": "고침"},
        {"op": "create", "type": "fact", "title": "둘째", "summary": "s", "body": "", "meta": {},
         "reason": "만듦2", "project": None},
    ]


def _pending(env, ops=None, errors=()):
    cfg, store, old, chunk = env
    return J.make_pending(Prepared(ops if ops is not None else _ops(old), [], list(errors)), chunk, store, RUN, NOW)


def _fresh(cfg):
    s = NoteStore(cfg.brain_root, "run-2", NOW)
    s.scan()
    return s


def test_make_pending_shape(env):
    cfg, store, old, _ = env
    p = _pending(env)
    assert p["segments"] == [{"sid": "s1", "head": p["segments"][0]["head"], "from": 0, "to": 1}]
    assert p["ids"][0] and p["ids"][1] is None and p["ids"][2] and p["ids"][0] != p["ids"][2]
    assert p["before"][1] == J.text_sha((store.ids[old]).read_text(encoding="utf-8"))
    json.dumps(p)  # marks.json에 들어갈 수 있다


def test_apply_pending_fresh(env):
    cfg, store, old, _ = env
    p = _pending(env)
    done, errors = J.apply_pending(p, store)
    assert errors == [] and [(a.action, r) for a, r in done] == [("create", "만듦"), ("update", "고침"), ("create", "만듦2")]
    assert done[0][0].note_id == p["ids"][0] and done[1][0].version is not None
    assert (cfg.brain_root / done[0][0].path).exists()


def test_apply_pending_twice_same_result(env):
    cfg, store, old, _ = env
    p = _pending(env)
    first, _ = J.apply_pending(p, store)
    before = _snapshot(cfg.brain_root)
    again, errors = J.apply_pending(p, _fresh(cfg))  # 새 프로세스처럼
    assert _snapshot(cfg.brain_root) == before  # 쓰기 0회
    assert errors == [] and [a for a, _ in again] == [a for a, _ in first]


def test_reapply_after_partial(env):
    cfg, store, old, _ = env
    p = _pending(env)
    ops = _ops(old)
    from sb.notes import parse_op
    store.create(parse_op(ops[0]), note_id=p["ids"][0])  # 첫 op만 된 채 끊김
    done, errors = J.apply_pending(p, _fresh(cfg))
    assert errors == [] and [a.action for a, _ in done] == ["create", "update", "create"]
    assert len(list((cfg.brain_root / "base").glob("새 노트*.md"))) == 1


def test_update_version_only_saved(env):
    cfg, store, old, _ = env
    p = _pending(env)
    text = store.ids[old].read_text(encoding="utf-8")
    store._save_version(old, "update", store.ids[old], text)  # 사본만 쓰고 노트는 그대로인 채 끊김
    done, _ = J.apply_pending(p, _fresh(cfg))
    versions = sorted((cfg.brain_root / "archive" / "versions" / old).glob("*.json"))
    assert len(versions) == 2 and all(json.loads(v.read_text())["content"] == text for v in versions)
    assert done[1][0].version is not None and "새 본문" in store.ids[old].read_text(encoding="utf-8")


def test_reapply_keeps_op_errors(env):
    cfg, store, old, _ = env
    bad = [{"op": "update", "id": "없는-id", "meta": {}, "body": "x", "reason": "r"}]
    p = _pending(env, bad, errors=["op 9: 앞서 거부"])
    first = J.apply_pending(p, store)[1]
    assert first == ["op 9: 앞서 거부", "적용 1: 없는 노트 id: 없는-id"]
    assert J.apply_pending(p, _fresh(cfg))[1] == first


def test_oserror_raises_apply_aborted(env, monkeypatch):
    cfg, store, old, _ = env
    p = _pending(env)
    import sb.notes
    real = sb.notes.atomic_write_text
    calls = []

    def flaky(path, text):
        calls.append(path)
        if len(calls) == 2:  # update의 고치기 전 사본 쓰기
            raise OSError(28, "디스크 가득 참")
        real(path, text)
    monkeypatch.setattr(sb.notes, "atomic_write_text", flaky)
    with pytest.raises(ApplyAborted) as e:
        J.apply_pending(p, store)
    assert [a.action for a in e.value.applied] == ["create"] and e.value.done[0][1] == "만듦"
    assert e.value.errors[-1] == "적용 3–3: 앞 쓰기 실패로 하지 않음"
    monkeypatch.setattr(sb.notes, "atomic_write_text", real)
    done, errors = J.apply_pending(p, _fresh(cfg))  # 다음 실행이 이어서
    assert errors == [] and len(list((cfg.brain_root / "base").glob("새 노트*.md"))) == 1 and len(done) == 3
