from __future__ import annotations

import pytest

from fake_works import FakeWorks
from sb.config import Config
from sb.messenger import MessengerError, Question, get_messenger
from sb.messenger.works import WorksMessenger
from sb.messenger.works_api import WorksError, read_fault
from sb.messenger.works_msg import parse_key, works_len

WORKS_CONF = {"type": "works", "base": "https://works.example.invalid/v1.0/", "channel": "CH", "user": "UME",
              "sender": "USB"}
Q = Question("demote-20261217-ab12", "demote", "「노트」를 내릴까요?", (("demote", "내리기"), ("keep", "유지")))


@pytest.fixture
def fake():
    return FakeWorks()


@pytest.fixture
def cfg_with(tmp_path):
    def make(conf):
        return Config("work", "mac-mini-user", tmp_path / "brain", conf)
    return make


@pytest.fixture
def m(fake, cfg_with, tmp_path):
    return WorksMessenger(cfg_with(WORKS_CONF), api=fake.api, wallclock=fake.now, sleep=fake.advance,
                          sb_home=tmp_path / "sbhome")


def test_send_text_mentions_and_returns_key(m, fake):
    key = m.send_text("📒 보고")
    msg = fake.room("CH")[-1]
    assert msg["content"] == "@이름UME\n📒 보고" and parse_key(key)[2] == int(msg["messageId"])
    assert fake.received[-1] == "<@UME>\n📒 보고"


def test_send_text_escapes_body_not_mention(m, fake):
    m.send_text("a <b> & c")
    assert fake.received[-1] == "<@UME>\na &lt;b&gt; &amp; c"
    m.send_text("조용히", mention=False)
    assert fake.received[-1] == "조용히"


def test_mentioned_chunks_fit_with_head(m, fake):
    parent = m.send_text("요약")
    m.send_text("\n".join(["<&>" * 90] * 30), thread=parent)
    room = m.thread_room(parent)
    assert room == fake.thread_room_of(parse_key(parent)[2])
    assert len(fake.received) > 2
    assert all(len(raw) <= 2000 for raw in fake.received[1:])  # 받은 원문(escape 뒤, 멘션 토큰 포함)
    assert all(c["content"].startswith("@이름UME\n(") for c in fake.room(room))


def test_send_file_plain_unmentioned(m, fake, tmp_path):
    p = tmp_path / "r.md"
    p.write_text("# 보고\n1. [[노트]] — 이유\n", encoding="utf-8")
    parent = m.send_text("요약")
    key = m.send_file(p, thread=parent)
    body = fake.room(m.thread_room(parent))[0]["content"]
    assert body == "■ 보고\n1. 「노트」 — 이유" and "@" not in body
    assert parse_key(key)[1] == m.thread_room(parent)
    with pytest.raises(MessengerError):
        m.send_file(p)


def test_ask_top_level_with_numbers(m, fake):
    ref = m.ask(Q, thread="W:0000000001:CH:0000000001")
    msg = fake.room("CH")[-1]
    assert "threadChannelId" not in msg and "[질문 demote-20261217-ab12]" in msg["content"]
    assert "1. 내리기  2. 유지" in msg["content"] and msg["content"].startswith("@이름UME\n")
    assert parse_key(ref)[1] == "CH"
    room = m.reask(Q, ref)
    assert fake.room(room)[-1]["content"] == "@이름UME\n아직 답 없음 · 1. 내리기  2. 유지"


def test_maybe_resolved_by_lookup(m, fake):
    fake.drop_after_create("post")
    key = m.send_text("보고")
    assert parse_key(key)[2] == int(fake.room("CH")[-1]["messageId"])
    assert len(fake.sent()) == 1  # 다시 보내지 않았다


def test_maybe_not_found_raises(m, fake):
    fake.next_status("post", 503)
    with pytest.raises(WorksError) as e:
        m.send_text("보고")
    assert e.value.sent == "maybe"


def test_wrong_sender_blocks(m, fake, tmp_path):
    fake.post_sender = "UOTHER"
    with pytest.raises(WorksError) as e:
        m.send_text("x")
    assert e.value.kind == "wrong-sender"
    assert read_fault(m.cfg, tmp_path / "sbhome")["kind"] == "wrong-sender"
    n = len(fake.calls)
    with pytest.raises(WorksError):
        m.send_text("y")
    assert len(fake.calls) == n


@pytest.mark.parametrize("conf", [{}, {"user": "U", "sender": "U"}, {"user": "U", "sender": ""}])
def test_bad_config(conf, cfg_with):
    with pytest.raises(MessengerError):
        WorksMessenger(cfg_with({"type": "works", "base": "b", "channel": "c", **conf}), api=object())


def test_get_messenger_works(cfg_with, monkeypatch):
    monkeypatch.setattr("sb.messenger.works.read_token", lambda s: "t")
    m = get_messenger(cfg_with(WORKS_CONF))
    assert type(m).__name__ == "WorksMessenger" and m.channel() == "CH"


def test_maybe_thread_reply_resolves_room_from_parent(m, fake, cfg_with, tmp_path):
    parent = m.send_text("요약")
    m.send_text("본문", thread=parent, mention=False)
    fresh = WorksMessenger(cfg_with(WORKS_CONF), api=fake.api, wallclock=fake.now, sleep=fake.advance,
                           sb_home=tmp_path / "sbhome")
    fake.drop_after_create("thread")
    key = fresh.send_text("되짚기", thread=parent)
    assert parse_key(key)[1] == fake.thread_room_of(parse_key(parent)[2])
    assert sum(1 for raw in fake.received if raw.endswith("되짚기")) == 1


def test_incomplete_read_is_network_error(fake):
    import http.client
    real = fake.http

    def broken(req, timeout=None):
        real(req, timeout)
        raise http.client.IncompleteRead(b"")
    fake.api._opener = broken
    with pytest.raises(WorksError) as e:
        fake.api.post("CH", "x")
    assert (e.value.kind, e.value.sent) == ("network", "maybe")


def _hooked(fake, cfg, sb_home):
    """새 프로세스처럼: 고장 기록을 쓰는 WorksApi를 단 메신저."""
    from sb.messenger.works_api import WorksApi
    m = WorksMessenger(cfg, api=fake.api, wallclock=fake.now, sleep=fake.advance, sb_home=sb_home)
    m.api = WorksApi(fake.base, lambda: fake.token, opener=fake.http, clock=fake.now, sleep=fake.advance,
                     on_fault=m._on_fault)
    return m


def test_wrong_sender_fault_survives_read_until_good_send(fake, cfg_with, tmp_path):
    """다른 계정 토큰은 읽기에 성공한다: 새 프로세스의 첫 읽기 성공이 wrong-sender 기록을 지우지 않는다."""
    cfg, sb_home = cfg_with(WORKS_CONF), tmp_path / "sbhome"
    fake.post_sender = "UOTHER"
    with pytest.raises(WorksError):
        _hooked(fake, cfg, sb_home).send_text("x")
    m = _hooked(fake, cfg, sb_home)  # 봇이 다시 뜸
    m.api.list("CH", base_sec=0)
    assert read_fault(cfg, sb_home)["kind"] == "wrong-sender"
    fake.post_sender = "USB"  # 사용자가 보내는 계정 토큰으로 고침
    m.send_text("y")
    assert read_fault(cfg, sb_home) is None


def test_auth_fault_still_cleared_by_read(fake, cfg_with, tmp_path):
    from sb.messenger.works_api import record_fault
    from datetime import datetime
    cfg, sb_home = cfg_with(WORKS_CONF), tmp_path / "sbhome"
    record_fault(cfg, WorksError("list", "auth", 401), datetime.now().astimezone(), sb_home)
    _hooked(fake, cfg, sb_home).api.list("CH", base_sec=0)
    assert read_fault(cfg, sb_home) is None


@pytest.mark.parametrize("delay", [1.5, 4.0])
def test_maybe_lookup_waits_for_visibility(fake, cfg_with, tmp_path, delay):
    """결과 불명 조회는 글이 목록에 보일 때까지 조금 기다린 뒤 찾는다(바로 찾으면 못 찾아 다시 보내게 된다)."""
    fake.list_delay = delay
    m = WorksMessenger(cfg_with(WORKS_CONF), api=fake.api, wallclock=fake.now, sleep=fake.advance,
                       sb_home=tmp_path / "sbhome")
    fake.drop_after_create("post")
    key = m.send_text("보고")
    assert parse_key(key)[2] == int(fake.room("CH")[-1]["messageId"]) and len(fake.sent()) == 1


def test_maybe_lookup_gives_up_when_never_visible(fake, cfg_with, tmp_path):
    fake.list_delay = 1000
    m = WorksMessenger(cfg_with(WORKS_CONF), api=fake.api, wallclock=fake.now, sleep=fake.advance,
                       sb_home=tmp_path / "sbhome")
    fake.drop_after_create("post")
    with pytest.raises(WorksError) as e:
        m.send_text("보고")
    assert e.value.sent == "maybe"


@pytest.mark.parametrize("text", ["", "  \n  "])
def test_blank_unmentioned_text_not_sent(m, fake, text):
    """공백만 있는 글은 Works가 400을 낸다: 호출 전에 막는다."""
    with pytest.raises(MessengerError) as e:
        m.send_text(text, thread=None, mention=False)
    assert not isinstance(e.value, WorksError) and fake.calls == []
