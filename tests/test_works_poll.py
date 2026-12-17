from __future__ import annotations

from datetime import date, timedelta

import pytest

from sb.messenger import Question, record_question, set_question_ref
from sb.messenger.works_link import WorksPoller, load_state
from sb.messenger.works_msg import parse_key
from sb.report import Report
from test_bot import DATE
from works_util import make_link, make_world

TODAY = DATE


class PollWorld:
    def __init__(self, tmp_path):
        self.w = make_world(tmp_path, reply=None)
        self.fake = self.w.fake
        self.link = make_link(self.w)
        self.poller = WorksPoller(self.link, self.w.cfg)
        self.parent_id = self.w.parent_id
        self.question_ids = []

    def with_reports(self, n):
        for k in range(1, n + 1):
            d = (date.fromisoformat(DATE) - timedelta(days=k)).isoformat()
            r = Report(self.w.cfg, d, self.w.cfg.device, f"run{k}")
            key = self.w.m.send_text(f"📒 {d}")
            self.w.m.send_text("본문", thread=key, mention=False)
            r.add_message_ref(key, self.w.m.thread_room(key))
        self.fake.advance(5)
        return self

    def with_open_questions(self, n):
        for k in range(len(self.question_ids), len(self.question_ids) + n):
            q = Question(f"demote-20261207-q{k:03d}", "demote", f"Q{k}?", (("demote", "내리기"), ("keep", "유지")))
            record_question(self.w.cfg, q)
            ref = self.w.m.ask(q)
            set_question_ref(self.w.cfg, q.qid, ref=ref)
            self.question_ids.append(parse_key(ref)[2])
        self.fake.advance(5)
        return self

    def cursors(self):
        return load_state(self.w.cfg, self.w.sb_home)


@pytest.fixture
def poll_world(tmp_path):
    return PollWorld(tmp_path)


def test_round_reads_at_most_four(poll_world):
    w = poll_world.with_reports(13).with_open_questions(2)
    n = len(w.fake.calls)
    w.poller.round(TODAY)
    calls = w.fake.calls[n:]
    assert len(calls) <= 4 and calls[0] == ("list", "CH")


def test_no_top_level_read_without_unknown_questions(poll_world):
    w = poll_world.with_reports(5)
    n = len(w.fake.calls)
    w.poller.round(TODAY)
    assert ("list", "CH") not in w.fake.calls[n:] and len(w.fake.calls[n:]) == 3


def test_same_second_messages_neither_lost_nor_repeated(poll_world):
    w = poll_world
    s = w.fake.now()
    w.fake.says("1번 제외", thread=w.parent_id, sec=s)
    first = w.poller.round(TODAY)  # 지금 − 2초 전이라 아직 확정 안 됨
    w.fake.says("2번 제외", thread=w.parent_id, sec=s)
    w.fake.advance(3)
    second = w.poller.round(TODAY)
    third = w.poller.round(TODAY)
    assert first == []
    assert [(k, r.text) for k, r in first + second + third] == [("reply", "1번 제외"), ("reply", "2번 제외")]
    assert all(r.thread_ts == w.w.parent_key and r.channel == w.w.room for _, r in second)


def test_done_replies_not_returned(poll_world):
    w = poll_world
    msg = w.fake.says("1번 제외", thread=w.parent_id, sec=w.fake.now() - 10)
    w.fake.says(f"제외함: …\n반영함 · {msg['messageId']}", thread=w.parent_id, sender="USB", sec=w.fake.now() - 5)
    assert w.poller.round(TODAY) == []


def test_question_room_found_from_top_level(poll_world):
    w = poll_world.with_open_questions(1)
    w.fake.says("1", thread=w.question_ids[0])  # 사용자가 답해 스레드 방이 생김
    jobs = w.poller.round(TODAY)
    w.fake.advance(3)
    jobs += w.poller.round(TODAY)
    assert [(k, r.text) for k, r in jobs] == [("answer", "1")]
    ref = jobs[0][1].thread_ts
    assert w.cursors()["rooms"][ref] == w.fake.thread_room_of(w.question_ids[0])


def test_every_room_visited_within_minutes(poll_world):
    w = poll_world.with_reports(13)
    for _ in range(10):  # 30초 × 10 = 5분
        w.poller.round(TODAY)
        w.fake.advance(30)
    cursors = w.cursors()["cursors"]
    assert len(cursors) == 14 and all(c["full"] for c in cursors.values())


def test_hot_room_read_first(poll_world):
    w = poll_world.with_reports(13)
    for _ in range(5):
        w.poller.round(TODAY)
        w.fake.advance(30)
    w.fake.advance(700)  # 처음 읽은 우리 글도 HOT 밖
    w.fake.says("1번 제외", thread=w.parent_id)
    w.fake.advance(3)
    jobs = []
    for _ in range(5):  # 14개 방을 3개씩 돌면 5바퀴 안에 읽는다
        if jobs:
            break
        jobs += w.poller.round(TODAY)
        w.fake.advance(30)
    assert [r.text for _, r in jobs] == ["1번 제외"]
    for _ in range(3):  # 새 사용자 글이 있었던 방은 10분 동안 바퀴마다 먼저 읽는다
        n = len(w.fake.calls)
        w.poller.round(TODAY)
        assert ("list", w.w.room) in w.fake.calls[n:]
        w.fake.advance(30)


def test_budget_stops_round_without_moving_cursor(poll_world):
    w = poll_world
    w.fake.says("1번 제외", thread=w.parent_id)
    w.fake.advance(3)
    from sb.messenger.works_api import WorksError
    with pytest.raises(WorksError):
        for _ in range(30):  # 창을 다 쓴다
            w.link.messenger.api.list("CH", base_sec=0, wait=False)
    assert w.poller.round(TODAY) == []
    w.fake.advance(61)
    assert [r.text for _, r in w.poller.round(TODAY)] == ["1번 제외"]


def test_failed_room_keeps_cursor(poll_world):
    w = poll_world
    w.fake.says("1번 제외", thread=w.parent_id)
    w.fake.advance(3)
    w.fake.next_status("list", 500)
    assert w.poller.round(TODAY) == []
    assert [r.text for _, r in w.poller.round(TODAY)] == ["1번 제외"]


def test_report_with_unknown_room_found_by_round(tmp_path):
    w = PollWorld.__new__(PollWorld)
    w.w = make_world(tmp_path, rooms_known=False)  # 요약은 갔지만 보고 JSON에 방이 없음. 사용자가 답함
    w.fake, w.link = w.w.fake, make_link(w.w)
    w.poller = WorksPoller(w.link, w.w.cfg)
    jobs = []
    for _ in range(2):
        jobs += w.poller.round(TODAY)
        w.fake.advance(30)
    assert [(k, r.text) for k, r in jobs] == [("reply", "1번 제외. 틀림 / 2번 제외")]


def test_stuck_drive_does_not_stall_round(tmp_path, monkeypatch):
    """폴러의 드라이브 읽기(질문·보고)가 멈춰도 바퀴는 시간 제한 안에 끝나고, 멈춘 읽기를 또 시작하지 않는다."""
    import threading
    import time

    import sb.messenger as messenger
    w = PollWorld(tmp_path)
    w.fake.says("1번 제외", thread=w.parent_id)
    w.fake.advance(3)
    w.poller = WorksPoller(w.link, w.w.cfg, read_budget=0.2)
    gate = threading.Event()
    started = []
    real = messenger.open_questions

    def stuck(cfg, on_error=None):
        started.append(1)
        gate.wait(10)
        return real(cfg, on_error=on_error)
    monkeypatch.setattr(messenger, "open_questions", stuck)
    t0 = time.monotonic()
    assert w.poller.round(TODAY) == []
    assert w.poller.round(TODAY) == []  # 앞 읽기가 아직 멈춰 있음: 새로 시작하지 않는다
    assert time.monotonic() - t0 < 2 and len(started) == 1
    gate.set()
    for _ in range(50):
        if not w.poller.reading():
            break
        time.sleep(0.02)
    assert [r.text for _, r in w.poller.round(TODAY)] == ["1번 제외"]


def test_gone_room_does_not_take_a_slot_every_round(poll_world):
    """계속 404인 방은 바퀴마다 읽지 않는다(물러난다). 다른 방은 그대로 읽는다."""
    w = poll_world.with_reports(2)
    r = Report(w.w.cfg, "2026-11-01", w.w.cfg.device, "gone")
    key = w.w.m.send_text("📒 오래된 보고")
    r.add_message_ref(key, "nope")  # 방이 사라짐(404)
    w.fake.advance(5)
    w.poller.days = 60
    reads = 0
    for _ in range(20):  # 10분
        n = len(w.fake.calls)
        w.poller.round(TODAY)
        reads += w.fake.calls[n:].count(("list", "nope"))
        w.fake.advance(30)
    assert reads <= 2
    assert all(c.get("full") for room, c in w.cursors()["cursors"].items() if room != "nope")



def test_forbidden_room_backs_off_and_others_still_read(poll_world):
    """403인 방도 404 방처럼 그 방만 물러난다: 매 바퀴 첫 차례로 다시 걸려 다른 방을 막지 않는다(리뷰 12-17 #3)."""
    w = poll_world.with_reports(2)
    rooms = [room for room in w.fake.rooms if room != "CH"]
    bad = rooms[0]
    w.fake.forbidden.add(bad)
    reads, others = 0, 0
    for _ in range(20):  # 10분
        n = len(w.fake.calls)
        w.poller.round(TODAY)
        got = w.fake.calls[n:]
        reads += got.count(("list", bad))
        others += sum(1 for c in got if c[0] == "list" and c[1] not in (bad, "CH"))
        w.fake.advance(30)
    assert reads <= 2 and others > 0


def test_question_found_past_first_top_level_page(poll_world):
    """방을 모르는 질문 찾기가 최상위 1쪽(100개)에 갇히지 않는다: 답 없는 옛 질문 뒤 100개 넘게 지나 물은 질문도 찾는다."""
    w = poll_world.with_open_questions(1)  # 아직 답이 없는 옛 질문
    for i in range(120):
        w.fake.says(f"잡담 {i}", sender="UOTHER")
    w.fake.advance(5)
    w.with_open_questions(1)
    w.fake.says("1", thread=w.question_ids[1])
    w.fake.advance(5)
    jobs = []
    for _ in range(4):
        jobs += w.poller.round(TODAY)
        w.fake.advance(30)
    assert [(k, r.text) for k, r in jobs] == [("answer", "1")]
