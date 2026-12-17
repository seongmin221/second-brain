from __future__ import annotations

import json

import pytest

import sb

from sb.config import Config
from sb.notes import Applied
from sb.report import Report, find_by_message_ref, load_items, mark_excluded

DATE = "2026-12-07"
RUN = "20261207T093000-mac-mini-seongmin"


def _cfg(tmp_path, purpose="personal"):
    return Config(purpose, "mac-mini-seongmin", tmp_path / "brain", None)


def _ap(title, type_="lesson", action="create"):
    return Applied(action, f"id-{title}", f"base/{title}.md", None, None, title, type_)


def _report(tmp_path, purpose="personal", run=RUN):
    return Report(_cfg(tmp_path, purpose), DATE, "mac-mini-seongmin", run)


def test_numbering_promote_first(tmp_path):
    r = _report(tmp_path)
    r.add("extract", _ap("e1"), "x")
    r.add("extract", _ap("e2"), "x")
    r.add("promote", _ap("p1", action="move_tier"), "y")
    items = r.finalize()
    assert [(i.n, i.title) for i in items] == [(1, "p1"), (2, "e1"), (3, "e2")]
    data = json.loads((tmp_path / "brain" / "state" / "reports" / f"{DATE}.json").read_text())
    assert data["v"] == 1 and data["purpose"] == "personal" and data["runs"][0]["run_id"] == RUN
    assert [i["n"] for i in data["items"]] == [1, 2, 3] and data["message_refs"] == []


def test_unknown_stage(tmp_path):
    with pytest.raises(ValueError):
        _report(tmp_path).add("nope", _ap("a"), "x")


def test_second_run_continues(tmp_path):
    r = _report(tmp_path)
    for t in ("a", "b", "c"):
        r.add("extract", _ap(t), "x")
    r.finalize()
    r2 = _report(tmp_path, run="20261207T120000-macbook-air")
    r2.add("promote", _ap("d"), "x")
    items = r2.finalize()
    assert [(i.n, i.title) for i in items] == [(1, "a"), (2, "b"), (3, "c"), (4, "d")]
    assert [x["run_id"] for x in r2.runs] == [RUN, "20261207T120000-macbook-air"]


def _summary_report(tmp_path, purpose="personal"):
    r = _report(tmp_path, purpose)
    r.add("promote", _ap("A", action="move_tier"), "ra")
    r.add("promote", _ap("B", action="move_tier"), "rb")
    r.add("extract", _ap("o1", "observation"), "x")
    r.add("extract", _ap("o2", "observation"), "x")
    r.add("extract", _ap("l1", "lesson"), "x")
    r.add("extract", _ap("p1", "project", "update"), "x")
    r.add("lint", _ap("m1", "fact", "update"), "합침")
    r.finalize()
    return r


def test_summary_exact(tmp_path):
    r = _summary_report(tmp_path)
    assert r.summary_text(1_234_567) == (
        "📒 Second Brain (개인) 12/7\n장기기억 승급 2건\n 1. A — ra\n 2. B — rb\n"
        "단기기억 4건 (관찰 2 · 지식 1 · 일지 1) — 3–7번은 첨부 파일\n정리 1건 (lint 1)\n수집함 1.2MB\n📎 2026-12-07.md")


def test_summary_work_label(tmp_path):
    assert _summary_report(tmp_path, "work").summary_text(0).startswith("📒 Second Brain (회사) 12/7\n")


def test_summary_no_short_term(tmp_path):
    r = _report(tmp_path)
    r.add("promote", _ap("A"), "ra")
    r.finalize()
    assert r.summary_text(0) == "📒 Second Brain (개인) 12/7\n장기기억 승급 1건\n 1. A — ra\n단기기억 0건\n수집함 0.0MB\n📎 2026-12-07.md"


def test_markdown_sections_and_links(tmp_path):
    r = _summary_report(tmp_path)
    path = r.write()
    md = path.read_text()
    assert path == tmp_path / "brain" / "reports" / f"{DATE}.md"
    assert md.startswith("# 2026-12-07 보고 (개인)\n\n## 장기기억 승급\n1. [[A]] — ra\n2. [[B]] — rb\n")
    assert "## 단기기억\n### 관찰\n3. [[o1]] — x\n4. [[o2]] — x\n### 지식\n5. [[l1]] — x\n### 일지\n6. [[p1]] — x\n" in md
    assert "## 정리 (lint·보관)\n7. [[m1]] — 고침: 합침\n" in md
    assert f"## 실행\n- 기기 mac-mini-seongmin, sb {sb.__version__}, 실행 " + RUN in md


def test_failure_in_markdown(tmp_path):
    r = _report(tmp_path)
    r.fail("extract", "시간 초과")
    r.note("충돌 사본 1개: base/a 2.md")
    assert not r.is_empty()
    md = r.write().read_text()
    assert "- 실패: extract (시간 초과)" in md and "- 충돌 사본 1개: base/a 2.md" in md


def test_empty(tmp_path):
    assert _report(tmp_path).is_empty() is True


def test_load_and_mark_excluded(tmp_path):
    r = _summary_report(tmp_path)
    r.write()
    cfg = _cfg(tmp_path)
    items = load_items(cfg, DATE)
    assert items[2].note_id == "id-B" and items[3].title == "o1"
    mark_excluded(cfg, DATE, 2, "틀림")
    md = (tmp_path / "brain" / "reports" / f"{DATE}.md").read_text()
    assert "2. [[B]] — rb (제외됨: 틀림)" in md
    assert load_items(cfg, DATE)[2].excluded == "틀림"
    with pytest.raises(KeyError):
        mark_excluded(cfg, DATE, 99, "x")


def test_find_by_message_ref(tmp_path):
    r = _summary_report(tmp_path)
    r.add_message_ref("file-1")
    cfg = _cfg(tmp_path)
    assert find_by_message_ref(cfg, "file-1") == DATE
    assert find_by_message_ref(cfg, "file-2") is None
    assert Report(cfg, DATE, None, None).message_refs == ["file-1"]


def test_notes_only_not_empty(tmp_path):
    """리뷰 1-1: 그날 항목이 없어도 충돌 사본 줄이 있으면 보고 노트·메시지를 만든다."""
    r = _report(tmp_path)
    r.note("충돌 사본 1개: base/a 2.md")
    assert r.is_empty() is False
    assert "⚠️ 충돌 사본 1개: base/a 2.md" in r.summary_text(0)



def test_message_refs_accumulate_and_old_format(tmp_path):
    """리뷰 3-4: 같은 날 여러 실행의 ref를 모두 둔다. 이전 형식(message_ref 문자열)도 읽는다."""
    r = _report(tmp_path)
    r.add_message_ref("file-1")
    r.add_message_ref("file-3")
    cfg = _cfg(tmp_path)
    assert find_by_message_ref(cfg, "file-1") == DATE and find_by_message_ref(cfg, "file-3") == DATE
    path = tmp_path / "brain" / "state" / "reports" / "2026-12-06.json"
    path.write_text(json.dumps({"v": 1, "date": "2026-12-06", "purpose": "personal", "runs": [], "items": [],
                                "failures": [], "message_ref": "old-1"}))
    assert find_by_message_ref(cfg, "old-1") == "2026-12-06"
    assert Report(cfg, "2026-12-06", None, None).message_refs == ["old-1"]


# ---- 2a D1: 단계 중간 저장(번호 없이)과 나중 번호 매기기 ----

def test_report_save_keeps_unnumbered(tmp_path):
    r = _report(tmp_path)
    r.add("extract", _ap("e1"), "x")
    r.save()
    again = _report(tmp_path, run="run-2")
    assert [(i.n, i.title) for i in again.items] == [(0, "e1")]
    assert [x["run_id"] for x in again.runs] == [RUN, "run-2"]
    assert [(i.n, i.title) for i in again.finalize()] == [(1, "e1")]


def test_report_save_then_other_stage_numbers_in_order(tmp_path):
    r = _report(tmp_path)
    r.add("extract", _ap("e1"), "x")
    r.save()
    r.add("promote", _ap("p1", action="move_tier"), "y")
    assert [(i.n, i.title) for i in r.finalize()] == [(1, "p1"), (2, "e1")]


def test_thread_rooms_saved_and_found(tmp_path):
    from sb.report import thread_room_of
    cfg = _cfg(tmp_path)
    r = Report(cfg, "2026-12-16", "d", "run")
    r.add_message_ref("W:1:CH:1", "thr1")
    r.add_message_ref("W:2:CH:2")
    assert Report(cfg, "2026-12-16", None, None).thread_rooms == {"W:1:CH:1": "thr1"}
    assert thread_room_of(cfg, "W:1:CH:1") == "thr1" and thread_room_of(cfg, "W:9:CH:9") is None
