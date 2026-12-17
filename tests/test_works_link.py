from __future__ import annotations

import pytest

import sb.bot as bot
from test_bot import FakeLlm
from works_util import (applied_rows, lock_held, make_link, make_world, run_works_catch_up, works_env,
                        works_reply)

EXCLUDE_1 = {"exclude": [{"n": 1, "reason": "틀림"}], "undo": [], "unclear": ""}


@pytest.fixture
def works_world(tmp_path):
    return make_world(tmp_path)


def test_reply_applied_with_marker_then_done(works_world):
    w = works_world
    assert bot.process_reply(works_env(w), works_reply(w)) == "applied"
    texts = [m["content"] for m in w.fake.room(w.room)]
    assert f"처리 중 · {w.cfg.device} · {w.reply_id}" in texts
    assert texts[-1].startswith("@이름UME\n") and texts[-1].endswith(f"반영함 · {w.reply_id}")
    assert "제외함" in texts[-1]
    assert len(applied_rows(w)) == 1
    raw_marker = [r for r in w.fake.received if r.startswith("처리 중")]
    assert raw_marker and not raw_marker[0].startswith("<@")  # 처리 표시는 멘션하지 않는다


def test_other_live_marker_wins(works_world):
    w = works_world
    w.fake.says(f"처리 중 · other-mac · {w.reply_id}", thread=w.parent_id, sender="USB")
    llm = FakeLlm(EXCLUDE_1)
    n = len(w.fake.room(w.room))
    assert bot.process_reply(works_env(w, llm), works_reply(w)) == "skipped-busy"  # 다시 시도할 상태
    assert llm.calls == 0 and not lock_held(w) and applied_rows(w) == []
    assert len(w.fake.room(w.room)) == n  # 남의 표시가 살아 있으면 내 표시를 달지 않는다


def test_dead_device_marker_taken_over_after_stale(works_world):
    w = works_world
    w.fake.says(f"처리 중 · dead-mac · {w.reply_id}", thread=w.parent_id, sender="USB")
    assert bot.process_reply(works_env(w), works_reply(w)) == "skipped-busy"
    w.fake.advance(305)
    assert bot.process_reply(works_env(w), works_reply(w)) == "skipped-busy"
    w.fake.advance(300)
    assert bot.process_reply(works_env(w), works_reply(w)) == "applied"


def test_own_earlier_marker_counts_as_mine(works_world, monkeypatch):
    """처리 표시를 단 뒤 다시 읽기가 일시 오류로 실패해도, 다음 시도는 내 앞 표시를 내 것으로 보고 처리한다."""
    from sb.messenger.works_api import WorksError
    from sb.messenger.works_link import WorksLink
    w = works_world
    reply = works_reply(w)
    real = WorksLink.read_room
    calls = {"n": 0}

    def flaky(self, *a, **k):
        calls["n"] += 1
        if calls["n"] == 2:  # 표시를 단 뒤의 다시 읽기
            raise WorksError("list", "server", 503, "no")
        return real(self, *a, **k)
    monkeypatch.setattr(WorksLink, "read_room", flaky)
    assert bot.try_reply(works_env(w), reply) == "messenger-transient"
    w.fake.advance(300)
    assert bot.process_reply(works_env(w), reply) == "applied"
    assert sum(1 for m in w.fake.room(w.room) if m["content"].startswith("처리 중")) == 2


def test_stale_marker_is_taken_over(works_world):
    w = works_world
    w.fake.says(f"처리 중 · dead-mac · {w.reply_id}", thread=w.parent_id, sender="USB", sec=w.fake.now() - 601)
    assert bot.process_reply(works_env(w), works_reply(w)) == "applied"


def test_marker_for_other_reply_ignored(works_world):
    w = works_world
    w.fake.says(f"처리 중 · other-mac · {w.reply_id + 100}", thread=w.parent_id, sender="USB")
    assert bot.process_reply(works_env(w), works_reply(w)) == "applied"


def test_skipped_access_posts_no_marker(works_world):
    w = works_world
    n = len(w.fake.room(w.room))
    assert bot.process_reply(works_env(w, access=False), works_reply(w)) == "skipped-access"
    assert len(w.fake.room(w.room)) == n


def test_repaired_does_not_repeat_summary(works_world):
    w = works_world
    r = works_reply(w)
    bot.process_reply(works_env(w), r)
    n = len(w.fake.room(w.room))
    assert bot.process_reply(works_env(w), r) == "repaired"
    assert len(w.fake.room(w.room)) == n


def test_repaired_posts_missing_done(works_world, monkeypatch):
    w = works_world
    r = works_reply(w)
    link = make_link(w)
    monkeypatch.setattr(type(link), "finish", lambda self, *a, **k: (_ for _ in ()).throw(OSError("끊김")))
    with pytest.raises(OSError):
        bot.process_reply(works_env(w), r)
    monkeypatch.undo()
    assert len(applied_rows(w)) == 1
    assert bot.process_reply(works_env(w), r) == "repaired"
    assert w.fake.room(w.room)[-1]["content"].endswith(f"반영함 · {w.reply_id}")


def test_pending_skips_done_recalled_and_others(works_world):
    w = works_world
    bot.process_reply(works_env(w), works_reply(w))
    w.fake.says("2번 제외", thread=w.parent_id)
    gone = w.fake.says("3번", thread=w.parent_id)
    gone["messageStatus"] = "RECALLED"
    w.fake.says("남의 글", thread=w.parent_id, sender="UX")
    w.fake.says("", thread=w.parent_id)
    w.fake.says("입장", thread=w.parent_id, type="UNKNOWN")
    assert [r.text for r in make_link(w).pending(w.parent_key)] == ["2번 제외"]


def test_room_resolved_from_channel_when_unknown(tmp_path):
    w = make_world(tmp_path, rooms_known=False)  # 보고 JSON에 thread_rooms 없음, 사용자가 처음 답함
    link = make_link(w)
    assert link.room_of(w.parent_key) == w.fake.thread_room_of(w.parent_id)
    n = len(w.fake.calls)
    assert make_link(w).room_of(w.parent_key) == w.fake.thread_room_of(w.parent_id)  # 로컬에 적어 둠
    assert len(w.fake.calls) == n


def test_pending_without_room_is_empty(tmp_path):
    w = make_world(tmp_path, rooms_known=False, reply=None)
    w.fake.rooms["CH"][0].pop("threadChannelId")  # 스레드가 아직 없음
    assert make_link(w).pending(w.parent_key) == []


def test_catch_up_works(works_world):
    result, _ = run_works_catch_up(works_world)
    assert result.status == "ok" and result.counts["applied"] == 1 and result.counts["deferred"] == 0
    result, _ = run_works_catch_up(works_world)
    assert result.counts["applied"] == 0  # 완료 줄이 있어 건너뛴다


def test_catch_up_works_read_error_continues(works_world):
    w = works_world
    w.fake.next_status("list", 500)
    result, _ = run_works_catch_up(w)
    assert result.status == "ok" and result.counts["deferred"] == 1


# ---- Task 7: 질문 번호 답 ----

import sys  # noqa: E402

import sb.messenger as messenger_mod  # noqa: E402
from sb.messenger import Question, open_questions, record_question, set_question_ref  # noqa: E402
from sb.messenger.works_msg import parse_key  # noqa: E402

QID = "demote-20261207-ab12"


@pytest.fixture
def asked_works(tmp_path, monkeypatch):
    w = make_world(tmp_path, reply=None)
    calls = []
    mod = type(sys)("fake_works_handlers")

    def handler(cfg_, q, value, now):
        calls.append((value,))
        if value == "boom":
            raise RuntimeError("처리기 오류")
        return "내렸음"
    mod.h = handler
    monkeypatch.setitem(sys.modules, "fake_works_handlers", mod)
    monkeypatch.setitem(messenger_mod.ANSWER_HANDLERS, "demote", "fake_works_handlers:h")
    q = Question(QID, "demote", "X를 내릴까요?", (("demote", "내리기"), ("keep", "유지")), {})
    record_question(w.cfg, q)
    ref = w.m.ask(q)
    set_question_ref(w.cfg, QID, ref=ref)
    w.q, w.qref, w.qid_msg = q, ref, parse_key(ref)[2]
    w.handled = calls

    def answer(text):
        msg = w.fake.says(text, thread=w.qid_msg)
        w.qroom = w.fake.thread_room_of(w.qid_msg)
        w.answer_id = int(msg["messageId"])
        w.fake.advance(3)
        (w.answer,) = [r for r in make_link(w).question_pending(q) if r.ts.endswith(f"{w.answer_id:010d}")]
        return w
    w.with_answer = answer
    return answer("1")


@pytest.mark.parametrize("text,value", [("1", "demote"), (" 2 ", "keep"), ("유지", "keep"), ("3", None),
                                        ("음", None), ("0", None)])
def test_parse_choice(text, value):
    assert bot.parse_choice(text, (("demote", "내리기"), ("keep", "유지"))) == value


def test_number_answer_dispatched_once(asked_works):
    w = asked_works
    assert bot.handle_answer(works_env(w), w.answer) == "answered"
    assert w.handled == [("demote",)]
    last = w.fake.room(w.qroom)[-1]["content"]
    assert "→ 내리기 (내렸음)" in last and last.endswith(f"반영함 · {w.answer_id}")
    assert make_link(w).question_pending(w.q) == []
    n = len(w.fake.room(w.qroom))
    assert bot.handle_answer(works_env(w), w.answer) == "already"  # 같은 답이 큐에 한 번 더 있었음
    assert w.handled == [("demote",)]
    assert len(w.fake.room(w.qroom)) == n  # 이미 완료 줄이 있으면 "이미 처리됨"을 달지 않는다


def test_second_answer_after_answered_says_already(asked_works):
    w = asked_works
    bot.handle_answer(works_env(w), w.answer)
    w.with_answer("2")
    assert bot.handle_answer(works_env(w), w.answer) == "already"
    assert "이미 처리됨" in w.fake.room(w.qroom)[-1]["content"] and w.handled == [("demote",)]


def test_unclear_answer_asks_again(asked_works):
    w = asked_works.with_answer("글쎄")
    assert bot.handle_answer(works_env(w), w.answer) == "unclear"
    last = w.fake.room(w.qroom)[-1]["content"]
    assert "1 또는 2로 답해 주세요" in last and last.endswith(f"확인함 · {w.answer_id}")
    assert [q.qid for q in open_questions(w.cfg)] == [QID]


def test_answer_access_skipped_without_notice(asked_works):
    w = asked_works
    n = len(w.fake.room(w.qroom))
    assert bot.handle_answer(works_env(w, access=False), w.answer) == "skipped-access"
    assert len(w.fake.room(w.qroom)) == n and w.handled == []


def test_answer_handler_error_reopens(asked_works, monkeypatch):
    w = asked_works

    def boom(cfg_, q, value, now):
        raise RuntimeError("처리기 오류")
    sys.modules["fake_works_handlers"].h = boom
    assert bot.handle_answer(works_env(w), w.answer) == "failed"
    assert "처리하지 못함" in w.fake.room(w.qroom)[-1]["content"]
    assert [q.qid for q in open_questions(w.cfg)] == [QID] and not lock_held(w)


def test_catch_up_answers_before_questions_resent(asked_works):
    result, ctx = run_works_catch_up(asked_works)
    assert result.counts["answered"] == 1 and not open_questions(asked_works.cfg)


def test_sweep_questions_skips_unclear_then_answers(tmp_path, asked_works):
    w = asked_works
    w.fake.rooms[w.qroom].clear()  # 첫 답 "1"을 지우고 다시 답한다
    w.with_answer("글쎄")
    w.fake.says("2", thread=w.qid_msg)
    w.fake.advance(3)
    env = works_env(w)
    assert bot.sweep_questions(env, env.link) == (1, 0)
    assert [q.qid for q in open_questions(w.cfg)] == []
    assert w.handled == [("keep",)]
    assert "1 또는 2로 답해 주세요" in "\n".join(m["content"] for m in w.fake.room(w.qroom))


def test_bot_logs_have_no_room_ids(works_world):
    w = works_world
    logs = []
    env = works_env(w)
    env.log = logs.append
    env.link.log = logs.append
    w.fake.says(f"처리 중 · other-mac · {w.reply_id}", thread=w.parent_id, sender="USB")
    bot.try_reply(env, works_reply(w))
    w.fake.advance(700)
    bot.try_reply(env, works_reply(w))
    assert logs and not any(w.room in line or "CH" in line for line in logs)


def test_repaired_long_finish_does_not_resend_sent_chunks(works_world, monkeypatch):
    """되짚기를 나눠 보내다 끊기면, 다시 보낼 때 이미 간 앞 조각은 보내지 않고 남은 조각만 보낸다."""
    from sb.messenger.works import WorksMessenger
    from sb.messenger.works_api import WorksError
    w = works_world
    r = works_reply(w)
    link = make_link(w)
    text = "\n".join(f"줄 {i} " + "가" * 90 for i in range(40))  # 2,000자를 넘어 조각 여럿
    real = WorksMessenger._post_one
    sent = {"n": 0}

    def flaky(self, *a, **k):
        sent["n"] += 1
        if sent["n"] == 2:
            raise WorksError("thread", "server", 500, "no")
        return real(self, *a, **k)
    monkeypatch.setattr(WorksMessenger, "_post_one", flaky)
    with pytest.raises(WorksError):
        link.finish(r, text, repaired=False)
    monkeypatch.undo()
    link.finish(r, text, repaired=True)
    chunks = [m["content"] for m in w.fake.room(w.room) if m["sender"]["id"] == "USB" and "줄 0 " in m["content"]]
    assert len(chunks) == 1  # 첫 조각은 한 번만
    ours = [m["content"] for m in w.fake.room(w.room) if m["sender"]["id"] == "USB" and "(" in m["content"][:12]]
    heads = [c.split("\n")[1] for c in ours]
    n = len(heads)
    assert n >= 2 and heads == [f"({k}/{n})" for k in range(1, n + 1)]
    assert ours[-1].endswith(f"반영함 · {w.reply_id}")
    assert link.is_done(r)
