from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone

import pytest

import sb.messenger as m
from sb.config import Config
from sb.messenger import (MessengerError, NullMessenger, Question, dispatch_answer, get_messenger, mark_answered,
                          new_qid, open_questions, save_question)
from sb.messenger.file import FileMessenger

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=KST)


def _cfg(tmp_path, messenger=None):
    return Config("personal", "mac-mini-seongmin", tmp_path / "brain", messenger)


def _q(qid="demote-20261207-ab12"):
    return Question(qid, "demote", "X를 내릴까요?", (("yes", "내림"), ("no", "그대로")), {"note_id": "n1"})


def test_null_messenger_logs(tmp_path):
    nm = NullMessenger(tmp_path / "logs")
    assert nm.send_text("안녕") == ""
    assert nm.send_file(tmp_path / "r.md", thread="t") == ""
    lines = (tmp_path / "logs" / "messenger.log").read_text().splitlines()
    assert len(lines) == 2 and "안녕" in lines[0] and " text " in lines[0]


def test_file_messenger_records(tmp_path):
    fm = FileMessenger(tmp_path / "out")
    assert fm.send_text("요약") == "file-1"
    assert fm.send_file(tmp_path / "r.md", "첨부", thread="file-1") == "file-2"
    assert fm.ask(_q(), thread="file-1") == "file-3"
    rows = [json.loads(l) for l in (tmp_path / "out" / "messages.jsonl").read_text().splitlines()]
    assert [r["op"] for r in rows] == ["text", "file", "ask"]
    assert rows[0]["text"] == "요약" and rows[1]["thread"] == "file-1" and rows[1]["path"].endswith("r.md")
    assert rows[2]["question"]["qid"] == "demote-20261207-ab12" and rows[2]["question"]["options"][0] == ["yes", "내림"]


def test_get_messenger_by_type(tmp_path):
    assert isinstance(get_messenger(_cfg(tmp_path), tmp_path / "logs"), NullMessenger)
    fm = get_messenger(_cfg(tmp_path, {"type": "file", "dir": str(tmp_path / "o")}), tmp_path / "logs")
    assert isinstance(fm, FileMessenger) and fm.dir == tmp_path / "o"
    with pytest.raises(MessengerError):
        get_messenger(_cfg(tmp_path, {"type": "nope"}), tmp_path / "logs")


def test_get_messenger_slack_missing(tmp_path, monkeypatch):
    real = m.importlib.import_module

    def fake(name, *a):
        if name == "sb.messenger.slack":
            raise ImportError("no slack")
        return real(name, *a)

    monkeypatch.setattr(m.importlib, "import_module", fake)
    with pytest.raises(MessengerError):
        get_messenger(_cfg(tmp_path, {"type": "slack"}), tmp_path / "logs")


def test_new_qid():
    qid = new_qid("demote", NOW)
    assert qid.startswith("demote-20261207-") and len(qid) == len("demote-20261207-") + 4


def test_question_store(tmp_path):
    cfg = _cfg(tmp_path)
    save_question(cfg, _q(), "2026-12-07")
    qs = open_questions(cfg)
    assert qs == [_q()]
    save_question(cfg, _q(), "2026-12-07")
    save_question(cfg, _q(), "2026-12-08")
    data = json.loads((tmp_path / "brain" / "state" / "questions" / "demote-20261207-ab12.json").read_text())
    assert data["asked"] == ["2026-12-07", "2026-12-08"] and data["status"] == "open" and data["v"] == 1


def test_mark_answered_once(tmp_path):
    cfg = _cfg(tmp_path)
    save_question(cfg, _q(), "2026-12-07")
    assert mark_answered(cfg, _q().qid, "yes", "U1", NOW) is True
    assert mark_answered(cfg, _q().qid, "no", "U1", NOW) is False
    assert open_questions(cfg) == []
    assert mark_answered(cfg, "demote-20990101-zzzz", "yes", "U1", NOW) is False


def test_dispatch_calls_handler(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    save_question(cfg, _q(), "2026-12-07")
    calls = []
    mod = type(sys)("fake_handlers")

    def handler(cfg_, q, value, now):
        calls.append((q.qid, value))
        return f"{q.payload['note_id']} 내림"
    mod.h = handler
    monkeypatch.setitem(sys.modules, "fake_handlers", mod)
    monkeypatch.setitem(m.ANSWER_HANDLERS, "demote", "fake_handlers:h")
    assert dispatch_answer(cfg, _q().qid, "maybe", "U1", NOW) == "모르는 답: maybe"
    assert dispatch_answer(cfg, _q().qid, "yes", "U1", NOW) == "n1 내림"
    assert dispatch_answer(cfg, _q().qid, "yes", "U1", NOW) == "이미 처리됨"
    assert calls == [(_q().qid, "yes")]
    assert dispatch_answer(cfg, "demote-20990101-zzzz", "yes", "U1", NOW) == "없는 질문"


def _handlers(monkeypatch, fn):
    mod = type(sys)("fake_handlers2")
    mod.h = fn
    monkeypatch.setitem(sys.modules, "fake_handlers2", mod)
    monkeypatch.setitem(m.ANSWER_HANDLERS, "demote", "fake_handlers2:h")


def test_dispatch_handler_error_reopens(tmp_path, monkeypatch):
    """리뷰 2-4: 처리기가 실패하면 질문을 open으로 되돌려 다시 답할 수 있다."""
    cfg = _cfg(tmp_path)
    save_question(cfg, _q(), "2026-12-07")

    def boom(cfg_, q, value, now):
        raise RuntimeError("처리 실패")
    _handlers(monkeypatch, boom)
    with pytest.raises(RuntimeError):
        dispatch_answer(cfg, _q().qid, "yes", "U1", NOW)
    assert [q.qid for q in open_questions(cfg)] == [_q().qid]
    _handlers(monkeypatch, lambda cfg_, q, value, now: "됨")
    assert dispatch_answer(cfg, _q().qid, "yes", "U1", NOW) == "됨"


def test_dispatch_no_handler_keeps_open(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    save_question(cfg, _q(), "2026-12-07")
    monkeypatch.delitem(m.ANSWER_HANDLERS, "demote")
    with pytest.raises(MessengerError):
        dispatch_answer(cfg, _q().qid, "yes", "U1", NOW)
    assert [q.qid for q in open_questions(cfg)] == [_q().qid]



def test_open_questions_skips_broken_file(tmp_path):
    """리뷰 3-2: 질문 파일 하나가 깨져도 나머지는 읽고, 건너뛴 것을 알린다."""
    cfg = _cfg(tmp_path)
    save_question(cfg, _q(), "2026-12-07")
    folder = tmp_path / "brain" / "state" / "questions"
    (folder / "demote-20261207-bad1.json").write_text(json.dumps({"v": 1, "qid": "demote-20261207-bad1",
                                                                  "status": "open"}))
    (folder / "demote-20261207-bad2.json").write_text("{깨짐")
    warns = []
    assert [q.qid for q in open_questions(cfg, on_error=warns.append)] == [_q().qid]
    assert len(warns) == 2 and all(w.startswith("WARN 질문 파일을 건너뜀") for w in warns)


def test_answered_questions(tmp_path):
    """2c가 처리기 안에서 끊긴 답을 찾는다: answered이고 kind가 맞는 것만, 답 기록과 함께."""
    cfg = _cfg(tmp_path)
    save_question(cfg, _q("demote-20261207-aaaa"), "2026-12-07")
    save_question(cfg, _q("demote-20261207-bbbb"), "2026-12-07")
    save_question(cfg, Question("promote_full-20261207-cccc", "promote_full", "t", (("swap", "바꿈"),), {}),
                  "2026-12-07")
    assert mark_answered(cfg, "demote-20261207-bbbb", "yes", "U1", NOW)
    assert mark_answered(cfg, "promote_full-20261207-cccc", "swap", "U1", NOW)
    got = m.answered_questions(cfg, ("demote",))
    assert [(q.qid, a["value"], a["by"]) for q, a in got] == [("demote-20261207-bbbb", "yes", "U1")]
    assert {q.qid for q, _ in m.answered_questions(cfg, ("demote", "promote_full"))} == {
        "demote-20261207-bbbb", "promote_full-20261207-cccc"}


def test_question_ref_saved_and_found(tmp_path):
    from sb.config import Config
    from sb.messenger import Question, find_question_by_ref, question_ref, record_question, set_question_ref
    cfg = Config("work", "d", tmp_path / "brain", None)
    q = Question("demote-20261216-ab12", "demote", "X?", (("demote", "내리기"), ("keep", "유지")))
    record_question(cfg, q)
    assert question_ref(cfg, q.qid) == (None, None)
    set_question_ref(cfg, q.qid, ref="W:1:CH:5")
    set_question_ref(cfg, q.qid, thread_room="thr2")
    assert question_ref(cfg, q.qid) == ("W:1:CH:5", "thr2")
    assert find_question_by_ref(cfg, "W:1:CH:5").qid == q.qid and find_question_by_ref(cfg, "W:9:CH:9") is None
