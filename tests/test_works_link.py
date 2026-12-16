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
    assert bot.process_reply(works_env(w, llm), works_reply(w)) == "skipped-other"
    assert llm.calls == 0 and not lock_held(w) and applied_rows(w) == []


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
