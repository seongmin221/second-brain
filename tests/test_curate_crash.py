"""D1: 정리 단계 6–10과 버튼 답 처리기가 어느 쓰기 지점에서 끊겨도, 다시 돌리면 한 번에 돈 것과 같다 (2c 결정 5).

k번째 쓰기 직전에 Crash(BaseException, 프로세스가 죽은 것과 같음)를 내고, 새 프로세스처럼(새 NoteStore·Report·
run_id) 다시 돌린다. 노트 id는 경로 이름표로, qid·run_id의 무작위 꼬리는 빼고 견준다.

인덱스(9단계)는 lint(10단계)보다 먼저 돌므로, lint가 끊긴 뒤 다시 돌면 lint 몫이 인덱스 전에 적용되어 그날의 인덱스가
한 번에 돈 것과 다를 수 있다(다음 날 재생성이 같은 글을 만든다). 그래서 생성 파일은 마지막 노트로 한 번 더 만든 뒤 견준다:
"인덱스는 노트에서 다시 계산한 것과 같다"가 지킬 불변식이다.
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

from curate_util import NOW, FakeLlm, make_cfg, make_ctx, obs, put, session, use
import sb.curate as C
import sb.curate.promotion as PR
from sb import fsio
from sb.config import Config
from sb.curate import answers as A
from sb.curate.indexes import rebuild
from sb.frontmatter import parse
from sb.messenger import Question, mark_answered, record_question
from sb.notes import NoteStore

BODY = "## 패턴\n- 작게 나눈다\n## Claude가 적용할 때\n- 작게 나눠 제안\n## 예외\n- 아직 없음\n"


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


# ---- 기준 저장소 ----

ID = {k: f"20261101-{k}" for k in ("o1", "o2", "o3", "o4", "o5", "o6", "c1", "c2", "c3", "old", "p1", "lsn", "unu",
                                   "wdm", "occ", "pa", "pb", "g1", "g2", "t1", "t2", "new", "sup")}
QID = "demote-20261208-wwww"


def _respond(calls):
    def fn(prompt, schema):
        if "패턴 갱신 단계" in prompt:
            calls["patterns"] += 1
            return {"new": [{"title": "작게 나누기", "summary": "작게 나눈다", "kind": "작업 방식", "body": BODY,
                             "evidence": [ID["o1"], ID["o2"], ID["o3"]], "tags": ["방식"], "reason": "세 세션"}],
                    "updates": [{"id": ID["p1"], "add_evidence": [ID["o6"]], "add_counter": [], "summary": None,
                                 "body": None, "reason": "근거 더함"}]}
        if "장기 승급 단계" in prompt:
            calls["promote"] += 1
            return {"decisions": [{"id": ID["pa"], "promote": True, "reason": "자주 씀"},
                                  {"id": ID["pb"], "promote": True, "reason": "자주 씀"}]}
        calls["lint"] += 1
        return {"merges": [{"keep": ID["g1"], "drop": ID["g2"], "summary": "합친 요약", "body": "합친 본문\n",
                            "reason": "같은 방법"}], "contradictions": [],
                "tag_merges": [{"from": ["Python"], "to": "python", "reason": "같은 태그"}], "link_fixes": []}
    return fn


@pytest.fixture
def template(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(PR, "important_fits", lambda notes, raised: len(notes) <= 3)  # 둘째 승급은 자리 부족
    cfg = make_cfg(tmp_path_factory.mktemp("template"))
    for sid in ("s1", "s2", "s3", "s4", "s5"):
        session(cfg, sid)
    for i, k in enumerate(("o1", "o2", "o3")):            # 새 패턴이 될 관찰
        obs(cfg, f"관찰 {k}", sessions=[f"s{i + 1}"], weight=2, age=3 - i, note_id=ID[k])
    for i, k in enumerate(("o4", "o5", "o6")):            # 패턴 P1의 근거(o6은 이번에 더해짐)
        obs(cfg, f"관찰 {k}", sessions=[f"s{i + 2}"], weight=2, age=10, note_id=ID[k])
    for i, k in enumerate(("c1", "c2", "c3")):            # P1의 반증 셋 → 반증 질문
        obs(cfg, f"반증 {k}", sessions=[f"s{i + 1}"], weight=1, age=5, note_id=ID[k])
    obs(cfg, "아주 옛 관찰", weight=1, age=400, note_id=ID["old"])
    put(cfg, "base", "패턴 하나", "pattern", note_id=ID["p1"], age=20, kind="작업 방식",
        evidence=[ID["o4"], ID["o5"]], counter_evidence=[ID["c1"], ID["c2"], ID["c3"]], body=BODY)
    put(cfg, "base", "옛 교훈", "lesson", note_id=ID["lsn"], age=200)
    put(cfg, "important", "안 쓰는 장기", "lesson", note_id=ID["unu"], age=200)
    put(cfg, "important", "내릴 장기", "lesson", note_id=ID["wdm"], age=5)
    put(cfg, "important", "가끔 쓰는 장기", "lesson", note_id=ID["occ"], age=30)   # 자리 부족 질문의 Y
    use(cfg, ID["occ"], "marked", 20)   # 최근에 쓰여 강등 질문 대상은 아님
    for k in ("pa", "pb"):
        put(cfg, "base", f"승급 후보 {k}", "lesson", note_id=ID[k], age=30)
        use(cfg, ID[k], "marked", 1)
    put(cfg, "base", "git rebase 방법", "howto", note_id=ID["g1"], age=30, tags=["git"], body="rebase는\n")
    put(cfg, "base", "rebase 하는 법", "howto", note_id=ID["g2"], age=1, tags=["git"], body="rebase 순서\n")
    put(cfg, "base", "타입 힌트", "fact", note_id=ID["t1"], age=30, tags=["Python"])
    put(cfg, "base", "가상 환경", "fact", note_id=ID["t2"], age=30, tags=["python"])
    put(cfg, "base", "옛 방법", "reference", note_id=ID["sup"], age=10)
    put(cfg, "base", "새 방법", "reference", note_id=ID["new"], age=1, supersedes=[ID["sup"]])
    q = Question(QID, "demote", "내릴까요?", A.DEMOTE_OPTIONS, {"note_id": ID["wdm"], "title": "내릴 장기", "why": "full"})
    record_question(cfg, q)
    assert mark_answered(cfg, QID, "demote", "U1", NOW.replace(hour=9))   # 처리기 안에서 끊겨 applied 없음
    return cfg.brain_root


STEPS = ("update_patterns", "usage_and_archive", "promote", "rebuild_indexes", "lint")


def _run(brain: Path, run_id: str, calls: dict) -> None:
    cfg = Config("personal", "mac-mini-seongmin", brain, None)
    ctx = make_ctx(cfg, FakeLlm(_respond(calls)), run_id=run_id)
    for name in STEPS:
        getattr(C, name)(ctx)


_QID = re.compile(r"\b([a-z_]+-\d{8})-[a-z0-9]{4}\b")


def _state(brain: Path) -> dict:
    store = NoteStore(brain, "snapshot", NOW)
    store.scan()
    rebuild(store, 0)   # 생성 파일은 마지막 노트로 다시 만든 것과 견준다 (모듈 설명)
    labels = {}
    files = {}
    for p in sorted(brain.rglob("*")):
        rel = p.relative_to(brain).as_posix()
        if not p.is_file() or rel.startswith(("archive/versions/", "archive/inbox/", "inbox/", "usage/", "state/")):
            continue
        text = p.read_text(encoding="utf-8")
        if p.suffix == ".md":
            meta, _ = parse(text) if text.startswith("---\n") else ({}, "")
            if meta.get("id"):
                labels[str(meta["id"])] = f"ID<{rel}>"
        files[rel] = text

    def norm(text: str) -> str:
        for note_id, label in labels.items():
            text = text.replace(note_id, label)
        return _QID.sub(r"\1-QID", text)

    versions = set()
    for p in sorted((brain / "archive" / "versions").rglob("*.json")):
        v = json.loads(p.read_text(encoding="utf-8"))
        versions.add((labels.get(v["note_id"], v["note_id"]), v["action"], v["path"], norm(v["content"])))
    report = json.loads((brain / "state" / "reports" / f"{NOW.date()}.json").read_text(encoding="utf-8"))
    items = [(i["stage"], i["action"], labels.get(i["note_id"]), i["path"], i["type"], i["reason"],
              i["version"] is None) for i in report["items"]]
    questions = sorted((d["kind"], norm(json.dumps(d["payload"], ensure_ascii=False, sort_keys=True)), d["status"])
                       for d in (json.loads(p.read_text(encoding="utf-8"))
                                 for p in (brain / "state" / "questions").glob("*.json")))
    journal = json.loads((brain / "state" / "curate" / "journal.json").read_text(encoding="utf-8"))
    decisions = norm((brain / "state" / "curate" / "decisions.json").read_text(encoding="utf-8"))
    return {"files": {k: norm(v) for k, v in files.items()}, "versions": versions, "report": items,
            "notes": sorted(n["text"] for n in report["notes"]), "questions": questions,
            "journal": (journal["done"], journal["pending"], journal["last"]), "decisions": decisions}


def _fresh(template: Path, tmp_path: Path, name: str) -> Path:
    dst = tmp_path / name
    shutil.copytree(template, dst)
    return dst


def _calls():
    return {"patterns": 0, "promote": 0, "lint": 0}


@pytest.fixture
def baseline(template, tmp_path, writes):
    brain = _fresh(template, tmp_path, "base-run")
    calls = _calls()
    _run(brain, "run-1", calls)
    n = writes["n"]   # _state의 인덱스 재생성 쓰기는 세지 않는다
    return _state(brain), n, calls


def test_baseline_shape(baseline):
    state, n, calls = baseline
    assert calls == {"patterns": 1, "promote": 1, "lint": 1} and n >= 40
    stages = [(i[0], i[1], i[2]) for i in state["report"]]
    assert ("patterns", "create", "ID<base/작게 나누기.md>") in stages
    assert ("patterns", "update", "ID<base/패턴 하나.md>") in stages
    assert ("archive", "archive", "ID<archive/옛 교훈.md>") in stages
    assert ("archive", "archive", "ID<archive/아주 옛 관찰.md>") in stages
    assert ("archive", "archive", "ID<archive/옛 방법.md>") in stages
    assert ("promote", "move_tier", "ID<important/승급 후보 pa.md>") in stages
    assert ("lint", "update", "ID<base/git rebase 방법.md>") in stages and \
        ("lint", "archive", "ID<archive/rebase 하는 법.md>") in stages
    assert ("lint", "update", "ID<base/타입 힌트.md>") in stages
    assert "base/내릴 장기.md" in state["files"] and "base/승급 후보 pb.md" in state["files"]
    assert sorted(q[0] for q in state["questions"]) == ["counter_evidence", "demote", "demote", "promote_full"]
    [full] = [q for q in state["questions"] if q[0] == "promote_full"]   # Y는 강등을 물은 노트가 아니다 (리뷰 2)
    assert '"y": "ID<important/가끔 쓰는 장기.md>"' in full[1]
    assert state["journal"][0] == ["patterns", "usage_archive", "promote", "lint"] and state["journal"][1] is None


def test_crash_at_every_write_then_rerun_same_result(template, tmp_path, writes, baseline):
    expected, n, base_calls = baseline
    for k in range(n):
        brain = _fresh(template, tmp_path, f"crash-{k}")
        calls = _calls()
        writes["n"], writes["crash_at"] = 0, k
        with pytest.raises(Crash):
            _run(brain, "run-1", calls)
        writes["crash_at"] = None
        _run(brain, "run-2", calls)
        got = _state(brain)
        for key in expected:
            assert got[key] == expected[key], (k, key)
        extra = sum(calls.values()) - sum(base_calls.values())
        assert 0 <= extra <= 1, (k, calls)   # 커밋을 마친 단계의 LLM은 다시 부르지 않는다


@pytest.mark.parametrize("k,j", [(3, 0), (10, 5), (20, 2), (30, 12), (45, 1)])
def test_crash_twice(template, tmp_path, writes, baseline, k, j):
    expected, n, _ = baseline
    brain = _fresh(template, tmp_path, f"twice-{k}-{j}")
    calls = _calls()
    writes["n"], writes["crash_at"] = 0, min(k, n - 1)
    with pytest.raises(Crash):
        _run(brain, "run-1", calls)
    writes["n"], writes["crash_at"] = 0, j
    try:
        _run(brain, "run-2", calls)
    except Crash:
        pass
    writes["crash_at"] = None
    _run(brain, "run-3", calls)
    assert _state(brain) == expected


# ---- 처리기 안에서 끊김 → 다음 루틴 7단계가 마저 함 ----

HANDLER_CASES = [("demote", "demote"), ("demote", "keep"), ("demote", "raise"),
                 ("promote_full", "swap"), ("promote_full", "skip"),
                 ("counter_evidence", "keep"), ("counter_evidence", "revise"), ("counter_evidence", "archive")]


def _handler_brain(root: Path, kind: str) -> tuple:
    cfg = make_cfg(root)
    imp = put(cfg, "important", "장기 노트", "lesson", note_id="20261101-imp", age=5)
    x = put(cfg, "base", "올릴 교정", "correction", note_id="20261101-x", sessions=["s1"], age=5)
    p = put(cfg, "base", "패턴 P", "pattern", note_id="20261101-p", kind="작업 방식", counter_evidence=["o1"],
            age=5)
    payload = {"demote": {"note_id": imp, "title": "장기 노트", "why": "full"},
               "promote_full": {"x": x, "y": imp, "x_title": "올릴 교정", "y_title": "장기 노트", "reason": "r"},
               "counter_evidence": {"pattern": p, "title": "패턴 P", "counter": ["o1"]}}[kind]
    options = {"demote": A.DEMOTE_OPTIONS + (A.RAISE_OPTION,), "promote_full": A.PROMOTE_FULL_OPTIONS,
               "counter_evidence": A.COUNTER_OPTIONS}[kind]
    q = Question(f"{kind}-20261209-abcd", kind, "질문", options, payload)
    record_question(cfg, q)
    return cfg, q


def _handler_state(brain: Path) -> dict:
    out = {}
    for p in sorted(brain.rglob("*")):
        rel = p.relative_to(brain).as_posix()
        if p.is_file() and rel.startswith(("base/", "important/", "archive/2", "archive/올", "archive/패", "archive/장")):
            out[rel] = p.read_text(encoding="utf-8")
    out["decisions"] = (brain / "state" / "curate" / "decisions.json").read_text(encoding="utf-8")
    return out


@pytest.mark.parametrize("kind,value", HANDLER_CASES)
def test_handler_crash_then_routine_recheck(tmp_path, writes, kind, value):
    ref_cfg, q = _handler_brain(tmp_path / "ref", kind)
    assert mark_answered(ref_cfg, q.qid, value, "U1", NOW)
    writes["n"] = 0
    A.handle(ref_cfg, q, value, NOW)
    n = writes["n"]
    C.usage_and_archive(make_ctx(ref_cfg, run_id="r-ref"))
    expected = _handler_state(ref_cfg.brain_root)
    assert n >= 1
    for k in range(n):
        cfg, q = _handler_brain(tmp_path / f"k{k}", kind)
        assert mark_answered(cfg, q.qid, value, "U1", NOW)
        writes["n"], writes["crash_at"] = 0, k
        with pytest.raises(Crash):
            A.handle(cfg, q, value, NOW)
        writes["crash_at"] = None
        C.usage_and_archive(make_ctx(cfg, run_id="r-ref"))
        assert _handler_state(cfg.brain_root) == expected, (kind, value, k)
