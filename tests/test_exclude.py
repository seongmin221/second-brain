from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sb.config import Config
from sb.exclude import active_exclusions, exclude_item, excluded_path, find_version, undo_item
from sb.notes import CreateOp, NoteStore, UpdateOp
from sb.report import Report, load_items

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 7, 9, 30, tzinfo=KST)
LATER = datetime(2026, 12, 7, 20, 0, tzinfo=KST)
DATE = "2026-12-07"
RUN = "20261207T093000-mac-mini-seongmin"
KINDS = ["create", "update", "promote", "demote", "lint_update", "archive"]


def _cfg(tmp_path):
    return Config("personal", "mac-mini-seongmin", tmp_path / "brain", None)


def snapshot(root: Path) -> dict:
    """노트 파일 rel → 글 (archive/versions 제외)."""
    out = {}
    for top in ("base", "important", "archive", "projects"):
        for p in sorted((root / top).rglob("*.md")) if (root / top).is_dir() else []:
            rel = p.relative_to(root).as_posix()
            if not rel.startswith("archive/versions/"):
                out[rel] = p.read_text(encoding="utf-8")
    return out


def versions(root: Path) -> int:
    return len(list((root / "archive" / "versions").rglob("*.json"))) if (root / "archive" / "versions").is_dir() else 0


def make(tmp_path, kind: str):
    """kind 하나를 보고 항목(n=1)으로 만든다. (cfg, 항목 전 스냅샷, 항목 뒤 스냅샷)."""
    cfg = _cfg(tmp_path)
    root = cfg.brain_root
    (root / "state").mkdir(parents=True)
    pre = NoteStore(root, "20261201T000000-x", NOW)
    pre.scan()
    a = None
    if kind != "create":
        a = pre.create(CreateOp("lesson", "기존 노트", "요약", "처음 본문\n", {}, "r"))
        if kind == "demote":
            pre.move_tier(a.note_id, "important")
    before = snapshot(root)
    store = NoteStore(root, RUN, NOW)
    store.scan()
    if kind == "create":
        applied, stage = store.create(CreateOp("lesson", "새 노트", "요약", "본문\n", {}, "r")), "extract"
    elif kind == "update":
        applied, stage = store.update(UpdateOp(a.note_id, {"summary": "고친 요약"}, "고친 본문\n", "r")), "extract"
    elif kind == "lint_update":
        applied, stage = store.update(UpdateOp(a.note_id, {}, "lint가 고친 본문\n", "r")), "lint"
    elif kind == "promote":
        applied, stage = store.move_tier(a.note_id, "important"), "promote"
    elif kind == "demote":
        applied, stage = store.move_tier(a.note_id, "base"), "demote"
    elif kind == "archive":
        applied, stage = store.archive(a.note_id, "미사용"), "archive"
    report = Report(cfg, DATE, cfg.device, RUN)
    report.add(stage, applied, "이유")
    report.write()
    after = snapshot(root)
    return cfg, before, after


def fresh(cfg, run="20261207T200000-mac-mini-seongmin"):
    store = NoteStore(cfg.brain_root, run, LATER)
    store.scan()
    return store, Report(cfg, DATE, None, None)


def lines(cfg):
    p = excluded_path(cfg)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


@pytest.mark.parametrize("kind", KINDS)
def test_exclude_table(kind, tmp_path):
    cfg, before, after = make(tmp_path, kind)
    store, report = fresh(cfg)
    r = exclude_item(cfg, store, report, 1, "틀림", reply_ts="2000.1", device="d", now=LATER)
    assert r.ok and r.kind == "excluded", r.text
    snap = snapshot(cfg.brain_root)
    if kind == "create":
        assert not any(k.startswith("base/") for k in snap)
        [(rel, text)] = list(snap.items())
        assert rel == "archive/새 노트.md" and "archived_reason: 제외" in text
    else:
        assert snap == before
    md = (cfg.brain_root / "reports" / f"{DATE}.md").read_text(encoding="utf-8")
    assert "(제외됨: 틀림)" in md and load_items(cfg, DATE)[1].excluded == "틀림"
    [row] = lines(cfg)
    assert row["op"] == "exclude" and row["n"] == 1 and row["date"] == DATE and row["reason"] == "틀림"
    assert row["undo_version"] and row["reply_ts"] == "2000.1"


@pytest.mark.parametrize("kind", KINDS)
def test_exclude_twice_is_noop(kind, tmp_path):
    cfg, _, _ = make(tmp_path, kind)
    store, report = fresh(cfg)
    exclude_item(cfg, store, report, 1, "틀림", reply_ts="2000.1", device="d", now=LATER)
    snap, nv = snapshot(cfg.brain_root), versions(cfg.brain_root)
    store, report = fresh(cfg)
    r = exclude_item(cfg, store, report, 1, "다른 이유", reply_ts="2000.2", device="d", now=LATER)
    assert r.ok and r.kind == "skip" and "이미 제외" in r.text
    assert snapshot(cfg.brain_root) == snap and versions(cfg.brain_root) == nv and len(lines(cfg)) == 1


@pytest.mark.parametrize("kind", KINDS)
def test_exclude_resume_after_note_op(kind, tmp_path):
    """노트만 되돌리고 끊긴 상태(보고 표시·jsonl 없음)에서 다시 → 노트 그대로, 표시·jsonl 1줄, undo_version 찾음."""
    cfg, _, _ = make(tmp_path, kind)
    store, report = fresh(cfg)
    report_json = (cfg.brain_root / "state" / "reports" / f"{DATE}.json").read_text(encoding="utf-8")
    report_md = (cfg.brain_root / "reports" / f"{DATE}.md").read_text(encoding="utf-8")
    exclude_item(cfg, store, report, 1, "틀림", reply_ts="2000.1", device="d", now=LATER)
    done = snapshot(cfg.brain_root)
    first = lines(cfg)[0]
    # 끊긴 상태로 되감기: 노트는 되돌린 채, 표시와 jsonl만 지운다
    (cfg.brain_root / "state" / "reports" / f"{DATE}.json").write_text(report_json, encoding="utf-8")
    (cfg.brain_root / "reports" / f"{DATE}.md").write_text(report_md, encoding="utf-8")
    excluded_path(cfg).unlink()
    nv = versions(cfg.brain_root)
    store, report = fresh(cfg, run="20261207T210000-mac-mini-seongmin")
    r = exclude_item(cfg, store, report, 1, "틀림", reply_ts="2000.1", device="d", now=LATER)
    assert r.ok and r.kind == "excluded"
    assert snapshot(cfg.brain_root) == done and versions(cfg.brain_root) == nv
    [row] = lines(cfg)
    assert row["undo_version"] == first["undo_version"] and load_items(cfg, DATE)[1].excluded == "틀림"


def test_exclude_missing_number(tmp_path):
    cfg, _, after = make(tmp_path, "create")
    store, report = fresh(cfg)
    r = exclude_item(cfg, store, report, 99, "x", reply_ts="1", device="d", now=LATER)
    assert not r.ok and "99번" in r.text and snapshot(cfg.brain_root) == after and lines(cfg) == []


def test_exclude_no_version(tmp_path):
    cfg, _, after = make(tmp_path, "update")
    path = cfg.brain_root / "state" / "reports" / f"{DATE}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["items"][0]["version"] = None
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    store, report = fresh(cfg)
    r = exclude_item(cfg, store, report, 1, "x", reply_ts="1", device="d", now=LATER)
    assert not r.ok and "보관본" in r.text and snapshot(cfg.brain_root) == after


def test_exclude_empty_reason(tmp_path):
    cfg, _, _ = make(tmp_path, "create")
    store, report = fresh(cfg)
    exclude_item(cfg, store, report, 1, "", reply_ts="1", device="d", now=LATER)
    assert load_items(cfg, DATE)[1].excluded == "이유 없음"


@pytest.mark.parametrize("kind", KINDS)
def test_undo_restores(kind, tmp_path):
    cfg, _, after = make(tmp_path, kind)
    store, report = fresh(cfg)
    exclude_item(cfg, store, report, 1, "틀림", reply_ts="2000.1", device="d", now=LATER)
    store, report = fresh(cfg)
    r = undo_item(cfg, store, report, 1, reply_ts="2000.2", device="d", now=LATER)
    assert r.ok and r.kind == "undone", r.text
    assert snapshot(cfg.brain_root) == after
    assert load_items(cfg, DATE)[1].excluded is None
    assert "(제외됨" not in (cfg.brain_root / "reports" / f"{DATE}.md").read_text(encoding="utf-8")
    assert [l["op"] for l in lines(cfg)] == ["exclude", "undo"]
    # 되돌리기도 두 번 하면 아무것도 하지 않는다
    store, report = fresh(cfg)
    r = undo_item(cfg, store, report, 1, reply_ts="2000.3", device="d", now=LATER)
    assert not r.ok and len(lines(cfg)) == 2


def test_undo_not_excluded(tmp_path):
    cfg, _, after = make(tmp_path, "create")
    store, report = fresh(cfg)
    r = undo_item(cfg, store, report, 1, reply_ts="1", device="d", now=LATER)
    assert not r.ok and "제외되지 않음" in r.text and snapshot(cfg.brain_root) == after


def test_active_exclusions(tmp_path):
    cfg, _, _ = make(tmp_path, "create")
    store, report = fresh(cfg)
    exclude_item(cfg, store, report, 1, "a", reply_ts="1", device="d", now=LATER)
    assert [(e["date"], e["n"]) for e in active_exclusions(cfg)] == [(DATE, 1)]
    undo_item(cfg, store, report, 1, reply_ts="2", device="d", now=LATER)
    assert active_exclusions(cfg) == []
    excluded_path(cfg).write_text(excluded_path(cfg).read_text(encoding="utf-8") + "깨진 줄\n", encoding="utf-8")
    assert active_exclusions(cfg) == []  # 깨진 줄은 건너뛴다


def test_today_report_object_kept(tmp_path):
    """넘긴 Report 객체의 항목에 표시가 들어가고, 그 객체로 다시 write해도 표시가 남는다 (루틴 ctx.report)."""
    cfg, _, _ = make(tmp_path, "create")
    store, _ = fresh(cfg)
    ctx_report = Report(cfg, DATE, cfg.device, "20261207T200000-mac-mini-seongmin")
    exclude_item(cfg, store, ctx_report, 1, "틀림", reply_ts="1", device="d", now=LATER)
    assert ctx_report.items[0].excluded == "틀림"
    ctx_report.write()
    assert load_items(cfg, DATE)[1].excluded == "틀림"


def test_find_version_latest(tmp_path):
    cfg, _, _ = make(tmp_path, "update")
    store, _ = fresh(cfg)
    note_id = load_items(cfg, DATE)[1].note_id
    assert find_version(cfg.brain_root, note_id, "update") == load_items(cfg, DATE)[1].version
    assert find_version(cfg.brain_root, note_id, "archive") is None


def test_module_has_no_slack_sdk():
    import sb.exclude  # noqa: F401
    assert not any(name == "slack_sdk" or name.startswith("slack_sdk.") for name in sys.modules)


# ---- Task 3: 해석 ----

from types import SimpleNamespace  # noqa: E402

from sb.exclude import INTERPRET_SCHEMA, Plan, build_prompt, interpret  # noqa: E402


class FakeLlm:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def __call__(self, prompt, schema, **kw):
        self.calls.append((prompt, schema, kw))
        return SimpleNamespace(data=self.data)


def _report_with(tmp_path, count=5, excluded=()):
    cfg = _cfg(tmp_path)
    (cfg.brain_root / "state").mkdir(parents=True)
    store = NoteStore(cfg.brain_root, RUN, NOW)
    store.scan()
    report = Report(cfg, DATE, cfg.device, RUN)
    for i in range(count):
        report.add("extract", store.create(CreateOp("lesson", f"노트{i + 1}", "s", "b\n", {}, "r")), f"이유{i + 1}")
    report.finalize()
    for n in excluded:
        report.items[n - 1].excluded = "앞서"
    return cfg, report


def test_prompt_has_items_history_reply(tmp_path):
    _, report = _report_with(tmp_path, excluded=(2,))
    p = build_prompt(report, "3번 제외. 틀렸어", [{"reply_ts": "1.1", "excluded": [2], "undone": []}])
    assert "1. [extract/create] 노트1 — 이유1" in p and "2. [extract/create] 노트2 — 이유2 (제외됨: 앞서)" in p
    assert "제외 2" in p and "3번 제외. 틀렸어" in p and DATE in p and "<<" not in p
    assert "(없음)" in build_prompt(report, "x", [])


def test_interpret_ok(tmp_path):
    _, report = _report_with(tmp_path)
    plan = interpret(FakeLlm({"exclude": [{"n": 3, "reason": "틀림"}, {"n": 5, "reason": ""}], "undo": [],
                              "unclear": ""}), report, "3번 제외. 틀림 / 5번 제외", [])
    assert plan == Plan([(3, "틀림"), (5, "")], [], [], "")


def test_interpret_rejects_bad_numbers(tmp_path):
    """없는 번호만 해석에서 거부한다. 이미 제외됨·제외되지 않음은 lock 안의 exclude_item·undo_item이 본다."""
    _, report = _report_with(tmp_path, excluded=(2,))
    plan = interpret(FakeLlm({"exclude": [{"n": 99, "reason": ""}, {"n": 2, "reason": ""}, {"n": 1, "reason": "a"}],
                              "undo": [4, 98], "unclear": ""}), report, "x", [])
    assert plan.exclude == [(2, ""), (1, "a")] and plan.undo == [4]
    assert sorted(plan.rejected) == ["98번은 이 보고에 없음", "99번은 이 보고에 없음"]


def test_interpret_dedup_and_conflict(tmp_path):
    _, report = _report_with(tmp_path, excluded=(4,))
    plan = interpret(FakeLlm({"exclude": [{"n": 3, "reason": "a"}, {"n": 3, "reason": "b"}, {"n": 4, "reason": ""}],
                              "undo": [4, 4], "unclear": ""}), report, "x", [])
    assert plan.exclude == [(3, "a")]
    assert plan.undo == [] and plan.rejected == ["4번: 제외와 되돌리기를 함께 요청함"]


def test_rerun_of_same_reply_counts_as_done(tmp_path):
    """끊긴 같은 답장을 다시 처리하면, 그 답장이 이미 한 제외·되돌리기는 다시 하지 않고 한 것으로 돌려준다."""
    cfg, _, _ = make(tmp_path, "create")
    store, report = fresh(cfg)
    exclude_item(cfg, store, report, 1, "틀림", reply_ts="r1", device="d", now=LATER)
    store, report = fresh(cfg)
    assert exclude_item(cfg, store, report, 1, "틀림", reply_ts="r1", device="d", now=LATER).kind == "excluded"
    assert exclude_item(cfg, store, report, 1, "틀림", reply_ts="r2", device="d", now=LATER).kind == "skip"
    undo_item(cfg, store, report, 1, reply_ts="r3", device="d", now=LATER)
    store, report = fresh(cfg)
    assert undo_item(cfg, store, report, 1, reply_ts="r3", device="d", now=LATER).kind == "undone"
    assert undo_item(cfg, store, report, 1, reply_ts="r4", device="d", now=LATER).kind == "error"
    assert len(lines(cfg)) == 2


def test_interpret_bad_shapes(tmp_path):
    _, report = _report_with(tmp_path)
    plan = interpret(FakeLlm({"exclude": [{"n": "3"}, "x", {"n": True, "reason": ""}], "undo": ["a"],
                              "unclear": 5}), report, "x", [])
    assert plan.exclude == [] and plan.undo == [] and plan.unclear == "5" and len(plan.rejected) == 4


def test_interpret_passes_limits(tmp_path):
    _, report = _report_with(tmp_path)
    llm = FakeLlm({"exclude": [], "undo": [], "unclear": "질문임"})
    plan = interpret(llm, report, "고마워", [])
    assert plan.unclear == "질문임"
    prompt, schema, kw = llm.calls[0]
    assert schema == INTERPRET_SCHEMA and kw == {"model": "sonnet", "max_turns": 3, "timeout": 180}


def test_extract_prompt_reads_2b_exclusions(tmp_path):
    """2a 계획서 "2b 의존": 2b가 쓴 excluded.jsonl 줄이 extract 프롬프트의 제외 예시와 새 제외에 들어간다.
    되돌린 항목은 들어가지 않는다."""
    from sb.extract import exclusion_key
    from sb.extract import prompt as P
    cfg = _cfg(tmp_path)
    root = cfg.brain_root
    (root / "state").mkdir(parents=True)
    store = NoteStore(root, RUN, NOW)
    store.scan()
    report = Report(cfg, DATE, cfg.device, RUN)
    report.add("extract", store.create(CreateOp("lesson", "빼는 노트", "s", "b\n", {}, "r")), "이유")
    report.add("extract", store.create(CreateOp("pattern", "되돌린 노트", "s", "b\n", {}, "r")), "이유")
    report.write()
    store, report = fresh(cfg)
    assert exclude_item(cfg, store, report, 1, "이미 아는 내용", reply_ts="2000.1", device="d", now=LATER).ok
    assert exclude_item(cfg, store, report, 2, "틀림", reply_ts="2000.1", device="d", now=LATER).ok
    assert undo_item(cfg, store, report, 2, reply_ts="2000.2", device="d", now=LATER).ok

    examples = P.exclusions(cfg)
    assert [x["title"] for x in examples] == ["빼는 노트"]
    assert len({exclusion_key(x) for x in examples}) == 1  # 2a가 쓰는 키(date·n·at)가 있다
    chunk = P.Chunk([])
    chunk.new_exclusions = examples
    text = P.build_prompt(chunk, cfg, DATE, examples)
    line = "- [extract/create] 빼는 노트 (lesson): 이미 아는 내용"
    assert text.count(line) == 2  # 제외 예시와 "새로 제외된 것"
    assert "되돌린 노트" not in text

