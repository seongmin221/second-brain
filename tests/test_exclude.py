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
