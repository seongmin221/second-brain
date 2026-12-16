from __future__ import annotations

import sb.bot as bot
from sb.fsio import append_jsonl
from sb.link import SlackLink
from sb.messenger.works_api import WorksError
from sb.state import state_dir
from test_bot import ME, bot_env, reply_of, world  # noqa: F401  (fixture)


def test_applied_moves_but_old_rows_count(world):  # noqa: F811
    assert bot.applied_path(world.cfg) == state_dir(world.cfg) / "messenger" / "applied.jsonl"
    old = state_dir(world.cfg) / "slack" / "applied.jsonl"
    append_jsonl(old, {"v": 1, "reply_ts": world.reply_ts, "thread_ts": world.parent, "summary": "s"})
    assert bot.process_reply(bot_env(world), reply_of(world)) == "repaired"  # 옛 줄을 반영한 것으로 본다
    assert not bot.applied_path(world.cfg).exists()  # 새 줄을 쓰지 않았다


def test_new_rows_go_to_new_path(world):  # noqa: F811
    assert bot.process_reply(bot_env(world), reply_of(world)) == "applied"
    assert bot.applied_path(world.cfg).exists()
    assert not (state_dir(world.cfg) / "slack" / "applied.jsonl").exists()


def test_try_reply_generic_messenger_error(world):  # noqa: F811
    class L(SlackLink):
        def claim(self, reply):
            raise WorksError("post", "server", 503, "no")
    env = bot_env(world)
    env.link = L(env.api, ME, env.log)
    assert bot.try_reply(env, reply_of(world)) == "messenger-transient"

    class P(SlackLink):
        def claim(self, reply):
            raise WorksError("post", "rejected", 400, "no")
    env.link = P(env.api, ME, env.log)
    assert bot.try_reply(env, reply_of(world)) == "messenger-error"
    assert "messenger-transient" in bot.RETRY_STATES and "messenger-error" in bot.PARK_STATES


def test_late_claim_runs_after_lock_before_llm(world):  # noqa: F811
    order = []

    class Late(SlackLink):
        claim_when = "late"

        def claim(self, reply):
            order.append("claim")
            return False
    env = bot_env(world)
    env.link = Late(env.api, ME, env.log)
    inner = env.acquire
    env.acquire = lambda: order.append("lock") or inner()
    assert bot.process_reply(env, reply_of(world)) == "skipped-other"
    assert order == ["lock", "claim"] and env.llm.calls == 0
    assert not (state_dir(world.cfg) / "lock").exists()
