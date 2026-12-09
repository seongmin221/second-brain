"""D1: 추출·세션 정리가 어느 쓰기 지점에서 끊겨도, 다시 돌리면 한 번에 돈 것과 같다 (2a 결정 1·3).

k번째 쓰기 직전에 Crash(BaseException, 프로세스가 죽은 것과 같음)를 내고, 새 프로세스처럼(새 NoteStore·Report·
run_id) 다시 돌린다. 노트 id는 경로로, run_id는 빼고 견준다.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from extract_util import NOW, FakeLlm, entry, make_cfg, make_ctx, write_inbox
import sb.extract as X
import sb.extract.prompt as P
from sb import fsio
from sb.frontmatter import parse
from sb.notes import CreateOp, NoteStore


class Crash(BaseException):
    pass


_WRITERS = ("atomic_write_text", "append_jsonl", "move")


@pytest.fixture
def writes(monkeypatch):
    """sb.* 모듈이 가져다 쓰는 쓰기 함수를 모두 바꿔 끼운다. crash_at번째(0부터) 쓰기 직전에 Crash."""
    state = {"n": 0, "crash_at": None}
    originals = {name: getattr(fsio, name) for name in _WRITERS}

    def wrap(name):
        real = originals[name]

        def fn(*a, **kw):
            if state["crash_at"] is not None and state["n"] == state["crash_at"]:
                state["crash_at"] = None
                raise Crash(f"{name} #{state['n']}")
            state["n"] += 1
            return real(*a, **kw)
        return fn
    wrapped = {name: wrap(name) for name in _WRITERS}
    for mod_name, mod in list(sys.modules.items()):
        if mod is None or not (mod_name == "sb" or mod_name.startswith("sb.")):
            continue
        for name, real in originals.items():
            if getattr(mod, name, None) is real:
                monkeypatch.setattr(mod, name, wrapped[name])
    return state


EXCLUSION = {"v": 1, "op": "exclude", "date": "2026-12-08", "n": 3, "stage": "extract", "action": "create",
             "note_id": "x", "title": "틀린 노트", "type": "lesson", "reason": "틀림", "at": "2026-12-08T22:00:00+09:00"}


@pytest.fixture
def template(tmp_path_factory, monkeypatch):
    """기준 저장소: 있는 노트 하나, 세션 둘(완료 하나), 제외 하나. 묶음이 여럿이 되게 예산을 줄인다."""
    monkeypatch.setattr(P, "CHUNK_CHARS", 300)
    monkeypatch.setattr(X, "exclusions", lambda cfg: [EXCLUSION])
    root = tmp_path_factory.mktemp("template")
    cfg = make_cfg(root)
    old = NoteStore(cfg.brain_root, "seed", NOW).create(CreateOp("lesson", "있는 노트", "s", "옛 본문\n", {}, "r")).note_id
    write_inbox(cfg, "s1", [
        entry("user", "CREATE observation A를 고름", sid="s1"),
        entry("user", f"UPDATE {old} 새 본문", sid="s1", minute=1),
        entry("assistant", f"APPLIED {old}", sid="s1", minute=2),
        entry("note", "중요", sid="s1", minute=3, note_kind="mark", note_id=old),
        entry("note", "끝", sid="s1", minute=4, note_kind="end"),
    ])
    write_inbox(cfg, "s2", [
        entry("user", "CREATE correction su로 안내", sid="s2"),
        entry("user", "CREATE project second-brain", sid="s2", minute=1),
        entry("user", "BAD", sid="s2", minute=2),
    ])
    return cfg.brain_root


def _run(brain: Path, run_id: str) -> None:
    from sb.config import Config
    cfg = Config("personal", "mac-mini-seongmin", brain, None)
    ctx = make_ctx(cfg, FakeLlm(), run_id=run_id)
    X.extract(ctx)
    X.close_sessions(ctx)


def _state(brain: Path) -> dict:
    """견줄 결과. 노트 id → 'ID<경로>', run_id는 뺀다."""
    labels = {}
    notes = {}
    for top in ("base", "important", "projects", "archive"):
        for p in sorted((brain / top).rglob("*.md")):
            rel = p.relative_to(brain).as_posix()
            if rel.startswith(("archive/versions/", "archive/inbox/")):
                continue
            meta, _ = parse(p.read_text(encoding="utf-8"))
            if meta.get("id"):
                labels[str(meta["id"])] = f"ID<{rel}>"
            notes[rel] = p.read_text(encoding="utf-8")

    def norm(text: str) -> str:
        for note_id, label in labels.items():
            text = text.replace(note_id, label)
        return text

    versions = set()
    vdir = brain / "archive" / "versions"
    for p in sorted(vdir.rglob("*.json")) if vdir.is_dir() else []:
        v = json.loads(p.read_text(encoding="utf-8"))
        versions.add((labels.get(v["note_id"], v["note_id"]), v["action"], v["path"], norm(v["content"])))
    usage = set()
    for p in sorted((brain / "usage").glob("*.jsonl")) if (brain / "usage").is_dir() else []:
        usage |= {norm(l) for l in p.read_text(encoding="utf-8").splitlines()}
    report = json.loads((brain / "state" / "reports" / f"{NOW.date()}.json").read_text(encoding="utf-8"))
    items = [(i["stage"], i["action"], labels.get(i["note_id"]), i["path"], i["type"], i["reason"],
              (i["version"] is None)) for i in report["items"]]
    marks = json.loads((brain / "state" / "extract" / "marks.json").read_text(encoding="utf-8"))
    files = {}
    for top in ("inbox", "archive/inbox"):
        for p in sorted((brain / top).glob("*.jsonl")) if (brain / top).is_dir() else []:
            files[p.relative_to(brain).as_posix()] = p.read_bytes()
    return {"notes": {k: norm(v) for k, v in notes.items()}, "versions": versions, "usage": usage,
            "report": items, "marks": ({k: (v["line"], v["head"]) for k, v in marks["sessions"].items()},
                                       marks["pending"], marks["exclusions_seen"]), "inbox": files}


def _fresh(template: Path, tmp_path: Path, name: str) -> Path:
    dst = tmp_path / name
    shutil.copytree(template, dst)
    return dst


@pytest.fixture
def baseline(template, tmp_path, writes):
    brain = _fresh(template, tmp_path, "base-run")
    _run(brain, "run-1")
    return _state(brain), writes["n"]


def test_baseline_shape(baseline):
    state, n = baseline
    assert n >= 12  # 묶음 셋(세션 둘 + 제외)의 pending·노트·사본·usage·보고·표시·옮기기
    assert set(state["notes"]) == {"base/index.md", "base/있는 노트.md", "base/A를 고름.md", "base/su로 안내.md",
                                   "base/제외 관찰 틀린 노트.md", "projects/second-brain.md"}
    assert len(state["versions"]) == 1 and len(state["usage"]) == 2
    assert [i[1] for i in state["report"]].count("create") == 4 and state["marks"][1] is None
    assert set(state["inbox"]) == {"archive/inbox/s1.jsonl", "inbox/s2.jsonl"}


def test_crash_at_every_write_then_rerun_same_result(template, tmp_path, writes, baseline):
    expected, n = baseline
    for k in range(n):
        brain = _fresh(template, tmp_path, f"crash-{k}")
        writes["n"], writes["crash_at"] = 0, k
        with pytest.raises(Crash):
            _run(brain, "run-1")
        writes["crash_at"] = None
        _run(brain, "run-2")
        got = _state(brain)
        for key in expected:
            assert got[key] == expected[key], (k, key)


@pytest.mark.parametrize("k,j", [(1, 0), (3, 2), (5, 1), (8, 4), (11, 0)])
def test_crash_twice(template, tmp_path, writes, baseline, k, j):
    expected, n = baseline
    brain = _fresh(template, tmp_path, f"twice-{k}-{j}")
    writes["n"], writes["crash_at"] = 0, min(k, n - 1)
    with pytest.raises(Crash):
        _run(brain, "run-1")
    writes["n"], writes["crash_at"] = 0, j
    try:
        _run(brain, "run-2")
    except Crash:
        pass
    writes["crash_at"] = None
    _run(brain, "run-3")
    assert _state(brain) == expected
