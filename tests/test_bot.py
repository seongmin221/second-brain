from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import sb.bot as bot
import sb.exclude as exclude
from fake_slack import BOT_USER, DM, ME, FakeSlack
from sb.config import Config
from sb.llm import LlmError
from sb.lock import BOT_TTL, ROUTINE_TTL, acquire
from sb.messenger.file import FileMessenger
from sb.messenger.slack import SlackMessenger
from sb.notes import CreateOp, NoteStore
from sb.report import Report, load_items
from sb.routine import RunContext
from sb.state import state_dir, write_json

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 7, 9, 30, tzinfo=KST)
LATER = datetime(2026, 12, 7, 20, 0, tzinfo=KST)
DATE = "2026-12-07"
RUN = "20261207T093000-mac-mini-seongmin"


class Crash(BaseException):
    """프로세스가 그 자리에서 죽는 것을 흉내 낸다 (except Exception에 잡히지 않음)."""


class FakeLlm:
    """답장 글에 든 번호로 정해진 해석을 돌려준다. data를 바꾸면 그것을 돌려준다."""

    def __init__(self, data=None, error=None):
        self.data = data
        self.error = error
        self.calls = 0

    def __call__(self, prompt, schema, **kw):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return SimpleNamespace(data=self.data)


EXCLUDE_1_2 = {"exclude": [{"n": 1, "reason": "틀림"}, {"n": 2, "reason": ""}], "undo": [], "unclear": ""}


@pytest.fixture
def world(tmp_path):
    """brain(보고 1개, 새 노트 항목 2개), 가짜 Slack(보고 메시지와 사용자 답장 하나)."""
    cfg = Config("personal", "mac-mini-seongmin", tmp_path / "brain",
                 {"type": "slack", "user": ME, "channel": None})
    (cfg.brain_root / "state").mkdir(parents=True)
    store = NoteStore(cfg.brain_root, RUN, NOW)
    store.scan()
    report = Report(cfg, DATE, cfg.device, RUN)
    for i in (1, 2):
        report.add("extract", store.create(CreateOp("lesson", f"노트{i}", "s", "b\n", {}, "r")), f"이유{i}")
    report.write()
    fake = FakeSlack()
    parent = fake.post(DM, "📒 보고")
    report.add_message_ref(parent)
    reply_ts = fake.reply(DM, parent, "1번 제외. 틀림 / 2번 제외")
    return SimpleNamespace(cfg=cfg, fake=fake, parent=parent, reply_ts=reply_ts, sb_home=tmp_path / "sbhome",
                           tmp=tmp_path)


def reply_of(w, ts=None):
    ts = ts or w.reply_ts
    return bot.Reply(DM, w.parent, ts, ME, w.fake.find(DM, ts)["text"])


def bot_env(w, llm=None, access=True):
    return bot.Env(cfg=w.cfg, api=w.fake.api, holder="bot", llm=llm or FakeLlm(EXCLUDE_1_2), now=lambda: LATER,
                   log=lambda s: None, device=w.cfg.device, access_ok=lambda: access,
                   acquire=lambda: acquire(w.cfg, "bot", BOT_TTL, LATER, sleep=lambda s: None, sb_home=w.sb_home))


def routine_ctx(w, llm=None, messenger=None, today=DATE, report=None):
    lock = acquire(w.cfg, "routine", ROUTINE_TTL, LATER, sleep=lambda s: None, sb_home=w.sb_home)
    store = NoteStore(w.cfg.brain_root, "20261207T200000-mac-mini-seongmin", LATER)
    store.scan()
    report = report or Report(w.cfg, today, w.cfg.device, "20261207T200000-mac-mini-seongmin")
    messenger = messenger or SlackMessenger(w.cfg, api=w.fake.api)
    logs = []
    ctx = RunContext(w.cfg, LATER, today, "20261207T200000-mac-mini-seongmin", store, report, lock, messenger,
                     llm or FakeLlm(EXCLUDE_1_2), logs.append)
    return ctx


def run_catch_up(w, **kw):
    ctx = routine_ctx(w, **kw)
    try:
        return bot.catch_up(ctx), ctx
    finally:
        ctx.lock.release()


def note_paths(w):
    root = w.cfg.brain_root
    return sorted(p.relative_to(root).as_posix() for top in ("base", "important", "archive")
                  for p in (root / top).rglob("*.md") if "versions" not in p.parts)


def applied_rows(w):
    p = bot.applied_path(w.cfg)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def excluded_rows(w):
    p = exclude.excluded_path(w.cfg)
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def final_state(w):
    """끊김 비교용: 노트 경로, 보고 제외 표시, excluded.jsonl(op·n), applied 줄 수, 답장 반응."""
    items = load_items(w.cfg, DATE)
    return {
        "notes": note_paths(w),
        "marks": {n: i.excluded for n, i in items.items()},
        "excluded": [(r["op"], r["n"], bool(r["undo_version"])) for r in excluded_rows(w)],
        "applied": [(r["reply_ts"], r["excluded"], r["undone"]) for r in applied_rows(w)],
        "reactions": w.fake.reactions(DM, w.reply_ts),
    }


# ---- process_reply ----

def test_reply_applied(world):
    w = world
    assert bot.process_reply(bot_env(w), reply_of(w)) == "applied"
    assert note_paths(w) == ["archive/노트1.md", "archive/노트2.md"]
    assert load_items(w.cfg, DATE)[1].excluded == "틀림" and load_items(w.cfg, DATE)[2].excluded == "이유 없음"
    [row] = applied_rows(w)
    assert row["reply_ts"] == w.reply_ts and row["thread_ts"] == w.parent and row["excluded"] == [1, 2]
    assert row["holder"] == "bot" and row["date"] == DATE
    assert w.fake.reactions(DM, w.reply_ts) == {"white_check_mark": [BOT_USER]}
    [summary] = w.fake.bot_replies(DM, w.parent)
    assert summary.startswith("제외함: 1번 노트1 (틀림) · 2번 노트2 (이유 없음)")
    assert not (state_dir(w.cfg) / "lock").exists()  # 봇 lock을 풀었다


def test_reply_already_reacted_bot(world):
    w = world
    w.fake.api.call("reactions.add", channel=DM, timestamp=w.reply_ts, name="eyes")  # 다른 기기의 봇이 먼저
    llm = FakeLlm(EXCLUDE_1_2)
    assert bot.process_reply(bot_env(w, llm), reply_of(w)) == "skipped-other"
    assert llm.calls == 0 and applied_rows(w) == [] and note_paths(w) == ["base/노트1.md", "base/노트2.md"]


def test_reply_busy(world):
    w = world
    write_json(state_dir(w.cfg) / "lock", {"v": 1, "token": "x", "holder": "routine", "device": "other",
                                           "expires_at": (LATER + timedelta(hours=1)).isoformat()})
    assert bot.process_reply(bot_env(w), reply_of(w)) == "skipped-busy"
    assert w.fake.reactions(DM, w.reply_ts) == {} and applied_rows(w) == []
    assert note_paths(w) == ["base/노트1.md", "base/노트2.md"]


def test_reply_no_access(world):
    w = world
    assert bot.process_reply(bot_env(w, access=False), reply_of(w)) == "skipped-access"
    assert w.fake.reactions(DM, w.reply_ts) == {} and applied_rows(w) == []


def test_reply_llm_error(world):
    w = world
    assert bot.process_reply(bot_env(w, FakeLlm(error=LlmError("시간 초과"))), reply_of(w)) == "llm-failed"
    assert w.fake.reactions(DM, w.reply_ts) == {} and applied_rows(w) == []
    assert bot.process_reply(bot_env(w), reply_of(w)) == "applied"


def test_reply_not_report_thread(world):
    w = world
    other = w.fake.post(DM, "다른 글")
    ts = w.fake.reply(DM, other, "1번 제외")
    r = bot.Reply(DM, other, ts, ME, "1번 제외")
    assert bot.process_reply(bot_env(w), r) == "skipped-other"
    assert w.fake.reactions(DM, ts) == {} and applied_rows(w) == []


def test_reply_nothing_to_do(world):
    w = world
    llm = FakeLlm({"exclude": [], "undo": [], "unclear": "고맙다는 말"})
    assert bot.process_reply(bot_env(w, llm), reply_of(w)) == "applied"
    [summary] = w.fake.bot_replies(DM, w.parent)
    assert summary == "제외할 번호를 찾지 못함: 고맙다는 말"
    assert w.fake.reactions(DM, w.reply_ts) == {"white_check_mark": [BOT_USER]} and len(applied_rows(w)) == 1


def test_reply_rejected_numbers_in_summary(world):
    w = world
    llm = FakeLlm({"exclude": [{"n": 1, "reason": ""}, {"n": 9, "reason": ""}], "undo": [], "unclear": ""})
    bot.process_reply(bot_env(w, llm), reply_of(w))
    [summary] = w.fake.bot_replies(DM, w.parent)
    assert "제외함: 1번 노트1" in summary and "못 함: 9번은 이 보고에 없음" in summary


def test_undo_without_number_uses_history(world):
    """번호 없는 "되돌려"는 LLM이 스레드 기록으로 번호를 푼다(결정 Q4). 기록이 프롬프트에 들어간다."""
    w = world
    bot.process_reply(bot_env(w), reply_of(w))
    ts = w.fake.reply(DM, w.parent, "되돌려")
    seen = {}

    def llm(prompt, schema, **kw):
        seen["prompt"] = prompt
        return SimpleNamespace(data={"exclude": [], "undo": [1, 2], "unclear": ""})
    assert bot.process_reply(bot_env(w, llm), reply_of(w, ts)) == "applied"
    assert f"답장 {w.reply_ts}: 제외 1, 2" in seen["prompt"]
    assert note_paths(w) == ["base/노트1.md", "base/노트2.md"]
    assert w.fake.bot_replies(DM, w.parent)[-1].startswith("되돌림: 1번 노트1 · 2번 노트2")


# ---- 끊겨도 다시 돌리면 같은 결과 ----

def _crash_after_calls(target, attr, n=1):
    """target.attr를 감싸 n번째 부름이 끝난 뒤 Crash."""
    orig = getattr(target, attr)
    count = {"n": 0}

    def wrapped(*a, **kw):
        result = orig(*a, **kw)
        count["n"] += 1
        if count["n"] == n:
            raise Crash(attr)
        return result
    return orig, wrapped


@pytest.mark.parametrize("point", ["after_eyes", "after_note_op", "after_excluded_jsonl", "after_mark",
                                   "after_item_1_of_2", "after_applied", "after_check"])
def test_interrupted_then_rerun_same_result(point, world, tmp_path, monkeypatch):
    w = world
    # 끊기지 않고 한 번 돈 결과 (다른 brain에서)
    import shutil
    clean = SimpleNamespace(**vars(w))
    clean_root = tmp_path / "clean"
    shutil.copytree(str(w.cfg.brain_root), str(clean_root / "brain"))
    clean.cfg = Config("personal", "mac-mini-seongmin", clean_root / "brain", w.cfg.messenger)
    clean.fake = FakeSlack()
    clean.fake.messages = json.loads(json.dumps(w.fake.messages))
    clean.fake._ts = w.fake._ts
    clean.sb_home = clean_root / "sbhome"
    bot.process_reply(bot_env(clean), reply_of(clean))
    expected = final_state(clean)

    llm = FakeLlm(EXCLUDE_1_2)
    if point == "after_eyes":
        llm.error = Crash("after_eyes")
    elif point == "after_note_op":
        _, wrapped = _crash_after_calls(exclude.NoteStore, "archive")
        monkeypatch.setattr(exclude.NoteStore, "archive", wrapped)
    elif point == "after_excluded_jsonl":
        _, wrapped = _crash_after_calls(exclude, "append_jsonl")
        monkeypatch.setattr(exclude, "append_jsonl", wrapped)
    elif point == "after_mark":
        _, wrapped = _crash_after_calls(Report, "write")
        monkeypatch.setattr(Report, "write", wrapped)
    elif point == "after_item_1_of_2":
        _, wrapped = _crash_after_calls(bot, "exclude_item")
        monkeypatch.setattr(bot, "exclude_item", wrapped)
    elif point == "after_applied":
        w.fake.hooks["reactions.add"] = lambda p: (_ for _ in ()).throw(Crash(point)) \
            if p["name"] == "white_check_mark" else None
    elif point == "after_check":
        w.fake.hooks["chat.postMessage"] = lambda p: (_ for _ in ()).throw(Crash(point))
    with pytest.raises(Crash):
        bot.process_reply(bot_env(w, llm), reply_of(w))
    monkeypatch.undo()
    w.fake.hooks.clear()

    result, _ = run_catch_up(w)  # 다음 루틴의 Slack 응답 점검이 마저 처리한다
    assert final_state(w) == expected
    summaries = w.fake.bot_replies(DM, w.parent)
    assert len(summaries) == (0 if point == "after_check" else 1)  # ✅ 뒤 되짚는 답 하나를 잃는 것은 감수
    if point == "after_check":
        assert result.counts["applied"] == 0
    else:
        assert result.counts["applied"] == 1


def test_two_bots_one_applies(world):
    w = world
    assert bot.process_reply(bot_env(w), reply_of(w)) == "applied"
    assert bot.process_reply(bot_env(w), reply_of(w)) in ("skipped-other", "repaired")
    assert len(applied_rows(w)) == 1 and len(excluded_rows(w)) == 2
    assert len(w.fake.bot_replies(DM, w.parent)) == 1  # ✅가 이미 있으면 되짚는 답을 다시 하지 않는다


def test_two_bots_race_same_eyes(world):
    """두 번째 봇이 👀를 달 때 첫 번째가 아직 👀를 쥐고 있음 → 두 번째는 손을 뗀다."""
    w = world
    w.fake.api.call("reactions.add", channel=DM, timestamp=w.reply_ts, name="eyes")
    assert bot.process_reply(bot_env(w), reply_of(w)) == "skipped-other"


def test_bot_and_routine_overlap(world):
    """봇이 👀만 단 채 죽음 → 루틴 catch_up이 처리, 반영 1번."""
    w = world
    w.fake.api.call("reactions.add", channel=DM, timestamp=w.reply_ts, name="eyes")
    result, _ = run_catch_up(w)
    assert result.counts["applied"] == 1 and len(applied_rows(w)) == 1 and applied_rows(w)[0]["holder"] == "routine"
    assert w.fake.reactions(DM, w.reply_ts) == {"white_check_mark": [BOT_USER]}


# ---- catch_up ----

def test_catch_up_skips_checked(world):
    w = world
    bot.process_reply(bot_env(w), reply_of(w))  # 이미 ✅
    w.fake.reply(DM, w.parent, "1번 제외", user="UOTHER")
    w.fake.reply(DM, w.parent, "1번 제외", subtype="message_changed")
    w.fake.post(DM, "봇 글", thread_ts=w.parent)
    llm = FakeLlm(EXCLUDE_1_2)
    result, _ = run_catch_up(w, llm=llm)
    assert llm.calls == 0 and result.counts == {"applied": 0, "deferred": 0}


def test_pending_replies_filter():
    msgs = [
        {"ts": "1", "user": ME, "text": "보고", "thread_ts": "1"},  # 부모
        {"ts": "2", "user": ME, "text": "a", "thread_ts": "1"},
        {"ts": "3", "user": "UOTHER", "text": "b", "thread_ts": "1"},
        {"ts": "4", "user": ME, "text": "c", "thread_ts": "1", "subtype": "message_changed"},
        {"ts": "5", "user": ME, "text": "d", "thread_ts": "1", "bot_id": "B1"},
        {"ts": "6", "user": ME, "text": "e", "thread_ts": "1",
         "reactions": [{"name": "white_check_mark", "users": [BOT_USER]}]},
        {"ts": "7", "user": ME, "text": "f", "thread_ts": "1",
         "reactions": [{"name": "white_check_mark", "users": [ME]}, {"name": "eyes", "users": [BOT_USER]}]},
        {"ts": "8", "user": ME, "text": "g", "thread_ts": "1", "subtype": "thread_broadcast"},
        {"ts": "9", "user": ME, "text": "h", "thread_ts": "1", "subtype": "message_deleted"},
    ]
    assert [r.ts for r in bot.pending_replies(msgs, DM, ME, BOT_USER)] == ["2", "7", "8"]


@pytest.mark.parametrize("msg", [
    {"ts": "2", "user": ME, "text": "a", "thread_ts": "1"},
    {"ts": "2", "user": ME, "text": "a", "thread_ts": "1", "subtype": "thread_broadcast"},
    {"ts": "2", "user": ME, "text": "a", "thread_ts": "1", "subtype": "message_changed"},
    {"ts": "2", "user": ME, "text": "a", "thread_ts": "1", "subtype": "message_deleted"},
    {"ts": "2", "user": ME, "text": "a", "thread_ts": "1", "subtype": "bot_message", "bot_id": "B1"},
    {"ts": "2", "user": "UOTHER", "text": "a", "thread_ts": "1"},
    {"ts": "1", "user": ME, "text": "a", "thread_ts": "1"},
])
def test_event_and_sweep_agree(msg):
    """리뷰 1-5: 실시간 이벤트와 훑기가 같은 메시지를 같게 판정한다."""
    by_event = bot.reply_from_event({"type": "message", "channel": DM, **msg}, DM, ME)
    by_sweep = bot.pending_replies([msg], DM, ME, BOT_USER)
    assert (by_event is not None) == bool(by_sweep)
    assert (by_event is not None) == (msg.get("subtype") in (None, "thread_broadcast")
                                      and msg["user"] == ME and msg["ts"] != msg["thread_ts"])


def test_broadcast_reply_applied_by_catch_up(world):
    w = world
    w.fake.find(DM, w.reply_ts)["subtype"] = "thread_broadcast"
    result, _ = run_catch_up(w)
    assert result.counts["applied"] == 1 and note_paths(w) == ["archive/노트1.md", "archive/노트2.md"]


def test_catch_up_days_window(world):
    w = world
    old = "2026-11-20"
    data = json.loads((state_dir(w.cfg) / "reports" / f"{DATE}.json").read_text(encoding="utf-8"))
    data["date"] = old
    write_json(state_dir(w.cfg) / "reports" / f"{old}.json", data)
    (state_dir(w.cfg) / "reports" / f"{DATE}.json").unlink()
    llm = FakeLlm(EXCLUDE_1_2)
    result, _ = run_catch_up(w, llm=llm)
    assert llm.calls == 0 and "conversations.replies" not in w.fake.methods()


def test_catch_up_today_uses_ctx_report(world):
    """오늘 보고 항목 제외 → ctx.report 항목에 표시, 루틴 끝 write 뒤에도 남는다."""
    w = world
    ctx_report = Report(w.cfg, DATE, w.cfg.device, "20261207T200000-mac-mini-seongmin")
    result, ctx = run_catch_up(w, report=ctx_report)
    assert result.counts["applied"] == 1
    assert ctx_report.items[0].excluded == "틀림"
    ctx_report.write()  # 루틴 끝의 보고 노트 쓰기
    assert load_items(w.cfg, DATE)[1].excluded == "틀림"


def test_catch_up_not_slack(world):
    w = world
    result, _ = run_catch_up(w, messenger=FileMessenger(w.tmp / "out"))
    assert result.status == "skipped"


def test_catch_up_slack_error_continues(world):
    w = world
    # 다른 날 보고 하나 더: 그 스레드 읽기가 실패해도 오늘 보고는 처리한다
    other = "2026-12-06"
    parent2 = w.fake.post(DM, "📒 어제 보고")
    write_json(state_dir(w.cfg) / "reports" / f"{other}.json",
               {"v": 1, "date": other, "purpose": "personal", "runs": [], "items": [], "failures": [], "notes": [],
                "message_refs": [parent2]})
    w.fake.fail_next("conversations.replies", "ratelimited")
    result, ctx = run_catch_up(w)
    assert result.status == "ok" and result.counts["applied"] == 1


def test_catch_up_skips_file_refs(world):
    w = world
    path = state_dir(w.cfg) / "reports" / f"{DATE}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["message_refs"] = ["file:F1", ""] + data["message_refs"]
    write_json(path, data)
    result, _ = run_catch_up(w)
    assert result.counts["applied"] == 1
    assert all(c[1].get("ts") == w.parent for c in w.fake.calls if c[0] == "conversations.replies")


# ---- Task 5: 버튼 답 ----

import sys  # noqa: E402

import sb.messenger as messenger_mod  # noqa: E402
from sb.messenger import Question, load_question, record_question  # noqa: E402

QID = "demote-20261207-ab12"


@pytest.fixture
def asked(world, monkeypatch):
    w = world
    calls = []
    mod = type(sys)("fake_bot_handlers")

    def handler(cfg_, q, value, now):
        calls.append((q.qid, value))
        return "내렸음"
    mod.h = handler
    monkeypatch.setitem(sys.modules, "fake_bot_handlers", mod)
    monkeypatch.setitem(messenger_mod.ANSWER_HANDLERS, "demote", "fake_bot_handlers:h")
    q = Question(QID, "demote", "X를 내릴까요?", (("yes", "내림"), ("no", "그대로")), {})
    record_question(w.cfg, q)
    ts = SlackMessenger(w.cfg, api=w.fake.api).ask(q, thread=w.parent)
    w.q_ts, w.calls = ts, calls
    return w


def action_payload(w, value="yes", user=ME):
    msg = w.fake.find(DM, w.q_ts)
    return {"type": "block_actions", "user": {"id": user}, "channel": {"id": DM},
            "container": {"type": "message", "channel_id": DM, "message_ts": w.q_ts},
            "message": {"ts": w.q_ts, "thread_ts": w.parent, "text": msg["text"], "blocks": msg["blocks"]},
            "actions": [{"block_id": f"sbq:{QID}", "action_id": "sbq-0", "value": value}]}


def test_action_dispatches(asked):
    w = asked
    assert bot.handle_action(bot_env(w), action_payload(w), ME) == "answered"
    assert w.calls == [(QID, "yes")]
    msg = w.fake.find(DM, w.q_ts)
    assert "→ 내림 (내렸음)" in msg["text"] and not any(b.get("type") == "actions" for b in msg["blocks"])
    assert load_question(w.cfg, QID) is not None
    assert not (state_dir(w.cfg) / "lock").exists()


def test_action_twice(asked):
    w = asked
    bot.handle_action(bot_env(w), action_payload(w), ME)
    assert bot.handle_action(bot_env(w), action_payload(w, "no"), ME) == "answered"
    assert w.calls == [(QID, "yes")] and "이미 처리됨" in w.fake.find(DM, w.q_ts)["text"]


def test_action_other_user(asked):
    w = asked
    before = len(w.fake.calls)
    assert bot.handle_action(bot_env(w), action_payload(w, user="UOTHER"), ME) == "ignored"
    assert w.calls == [] and len(w.fake.calls) == before


def test_action_not_ours(asked):
    w = asked
    p = action_payload(w)
    p["actions"][0]["block_id"] = "other"
    assert bot.handle_action(bot_env(w), p, ME) == "ignored"


def test_action_no_access_keeps_buttons(asked):
    w = asked
    assert bot.handle_action(bot_env(w, access=False), action_payload(w), ME) == "skipped-access"
    assert w.calls == [] and any(b.get("type") == "actions" for b in w.fake.find(DM, w.q_ts)["blocks"])
    assert "다시 눌러" in w.fake.bot_replies(DM, w.parent)[-1]


def test_action_busy(asked):
    w = asked
    write_json(state_dir(w.cfg) / "lock", {"v": 1, "token": "x", "holder": "routine", "device": "other",
                                           "expires_at": (LATER + timedelta(hours=1)).isoformat()})
    assert bot.handle_action(bot_env(w), action_payload(w), ME) == "skipped-busy"
    assert w.calls == [] and "다른 기기" in w.fake.bot_replies(DM, w.parent)[-1]
    from sb.messenger import open_questions
    assert [q.qid for q in open_questions(w.cfg)] == [QID]


def test_action_handler_error(asked, monkeypatch):
    w = asked

    def boom(cfg_, q, value, now):
        raise RuntimeError("처리기 오류")
    sys.modules["fake_bot_handlers"].h = boom
    assert bot.handle_action(bot_env(w), action_payload(w), ME) == "failed"
    assert "처리하지 못함" in w.fake.bot_replies(DM, w.parent)[-1]
    from sb.messenger import open_questions
    assert [q.qid for q in open_questions(w.cfg)] == [QID]  # 다시 누를 수 있다
    assert not (state_dir(w.cfg) / "lock").exists()


# ---- Task 6: 상주 봇 ----

import threading  # noqa: E402
import time  # noqa: E402

from sb.drive import OK, PENDING, Access  # noqa: E402
from sb.state import local_get  # noqa: E402


class FakeSocket:
    def __init__(self):
        self.closed = False


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, minutes):
        self.t += timedelta(minutes=minutes)


def make_bot(w, accesses, clock=None, write_probe=None, probe_budget=1.0):
    seq = list(accesses)
    connects, acks = [], []

    def access(cfg, now, sb_home):
        return seq.pop(0) if len(seq) > 1 else seq[0]

    def connect(app_token, on_request, log):
        connects.append(app_token)
        return FakeSocket()

    def close(client):
        client.closed = True

    b = bot.Bot(w.cfg, SlackMessenger(w.cfg, api=w.fake.api), "xapp-test", connect=connect, close=close,
                access=access, write_probe=write_probe or (lambda cfg, now, sb_home: None),
                llm=FakeLlm(EXCLUDE_1_2), clock=clock or Clock(LATER), sleep=lambda s: None, sb_home=w.sb_home,
                log=lambda s: None, ack=lambda client, envelope_id: acks.append(envelope_id),
                probe_budget=probe_budget)
    b.connects, b.acks = connects, acks
    return b


def test_tick_connects_when_ok(world):
    w = world
    b = make_bot(w, [Access(OK, "업로드됨")])
    b.tick()
    assert b.connects == ["xapp-test"] and b.client is not None
    assert local_get(w.cfg, "bot-access-ok", w.sb_home) == LATER.isoformat()
    assert b.pending() == [("sweep", None)]  # 연결할 때 한 번 훑는다 (결정 Q3)
    b.drain()
    assert len(applied_rows(w)) == 1  # 밀린 답장을 반영했다


def test_tick_keeps_within_window(world):
    w = world
    clock = Clock(LATER)
    b = make_bot(w, [Access(OK, "ok"), Access(PENDING, "업로드되지 않음")], clock=clock)
    b.tick()
    for _ in range(3):
        clock.advance(5)
        b.tick()
    assert b.connects == ["xapp-test"] and not b.client.closed


def test_tick_disconnects_after_window(world):
    w = world
    clock = Clock(LATER)
    b = make_bot(w, [Access(OK, "ok"), Access(PENDING, "업로드되지 않음")], clock=clock)
    b.tick()
    client = b.client
    clock.advance(119)
    b.tick()
    assert b.client is client
    clock.advance(2)
    b.tick()
    assert b.client is None and client.closed
    # 다시 ok가 오면 다시 연결한다
    b._access = lambda cfg, now, sb_home: Access(OK, "ok")
    b.tick()
    assert len(b.connects) == 2


def test_tick_never_ok_stays_disconnected(world):
    w = world
    b = make_bot(w, [Access(PENDING, "앞 probe 없음")])
    b.tick()
    assert b.connects == [] and b.client is None


def test_tick_writes_probe_even_if_stuck(world):
    w = world
    release = threading.Event()
    calls = []

    def stuck(cfg, now, sb_home):
        calls.append(now)
        release.wait(5)
    b = make_bot(w, [Access(OK, "ok")], write_probe=stuck, probe_budget=0.2)
    t0 = time.monotonic()
    b.tick()
    release.set()
    assert time.monotonic() - t0 < 2 and calls and b.client is not None


def test_access_error_is_logged_not_raised(world):
    w = world
    b = make_bot(w, [Access(OK, "ok")])

    def boom(cfg, now, sb_home):
        raise OSError("디스크")
    b._access = boom
    b.tick()  # 예외 없이 지나간다
    assert b.client is None


def _event(**kw):
    e = {"type": "message", "channel": DM, "user": ME, "text": "1번 제외", "ts": "2.0", "thread_ts": "1.0"}
    e.update(kw)
    return {k: v for k, v in e.items() if v is not None}


@pytest.mark.parametrize("event,ok", [
    (_event(), True),
    (_event(user="UOTHER"), False),
    (_event(bot_id="B1"), False),
    (_event(subtype="message_changed"), False),
    (_event(subtype="message_deleted"), False),
    (_event(subtype="thread_broadcast"), True),  # 리뷰 1-5: "DM에도 보내기"로 단 답장
    (_event(thread_ts=None), False),
    (_event(ts="1.0"), False),
    (_event(channel="COTHER"), False),
    (_event(type="reaction_added"), False),
])
def test_reply_from_event(event, ok):
    r = bot.reply_from_event(event, DM, ME)
    if ok:
        assert r == bot.Reply(DM, "1.0", "2.0", ME, "1번 제외")
    else:
        assert r is None


def test_on_request_acks_first(world):
    w = world
    b = make_bot(w, [Access(OK, "ok")])
    b.tick()
    b.drain()
    ts = w.fake.reply(DM, w.parent, "1번 제외")
    req = SimpleNamespace(type="events_api", envelope_id="E1",
                          payload={"event": _event(ts=ts, thread_ts=w.parent, text="1번 제외")})
    b.on_request(b.client, req)
    assert b.acks == ["E1"] and len(b.pending()) == 1  # 처리는 작업 스레드(drain)에서
    other = SimpleNamespace(type="events_api", envelope_id="E2", payload={"event": _event(user="UOTHER")})
    b.on_request(b.client, other)
    assert b.acks == ["E1", "E2"] and len(b.pending()) == 1
    action = SimpleNamespace(type="interactive", envelope_id="E3", payload={"type": "block_actions"})
    b.on_request(b.client, action)
    assert [j[0] for j in b.pending()] == ["reply", "action"]


def test_worker_survives_errors(world, monkeypatch):
    w = world
    b = make_bot(w, [Access(OK, "ok")])
    seen = []

    def boom(env, reply):
        seen.append(reply.ts)
        raise RuntimeError("x")
    monkeypatch.setattr(bot, "process_reply", boom)
    other = w.fake.reply(DM, w.parent, "2번 제외")
    b.enqueue(("reply", reply_of(w)))
    b.enqueue(("reply", reply_of(w, other)))
    b.enqueue(("reply", reply_of(w)))  # 예외로 끝난 답장은 봇이 다시 하지 않는다 (리뷰 2)
    b.drain()
    assert seen == [w.reply_ts, other]


def test_bot_env_rechecks_access(world):
    """반영 직전 접근 확인(D86)은 check_access를 다시 부르고 창으로 본다."""
    w = world
    clock = Clock(LATER)
    b = make_bot(w, [Access(OK, "ok"), Access(PENDING, "p")], clock=clock)
    b.tick()
    env = b.env()
    assert env.access_ok() is True
    clock.advance(121)
    assert env.access_ok() is False


# ---- main ----

from conftest import write_cfg  # noqa: E402


def test_main_not_slack_exits_0(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path)))
    monkeypatch.setattr(bot, "LOG_DIR", tmp_path / "logs")
    assert bot.main(["run"]) == 0
    assert "Slack" in (tmp_path / "logs" / f"bot-{datetime.now().date().isoformat()}.log").read_text(encoding="utf-8")


def test_main_bad_config_exits_0(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_CONFIG", str(tmp_path / "없음.json"))
    monkeypatch.setattr(bot, "LOG_DIR", tmp_path / "logs")
    assert bot.main(["run"]) == 0


def test_main_usage(tmp_path):
    assert bot.main([]) == 2 and bot.main(["nope"]) == 2


def _slack_cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path, messenger={"type": "slack", "user": ME})))
    monkeypatch.setattr(bot, "LOG_DIR", tmp_path / "logs")


def test_main_no_token_exits_0(tmp_path, monkeypatch):
    import sb.messenger.slack as slack
    _slack_cfg(tmp_path, monkeypatch)

    def missing(service, run=None):
        raise slack.SlackError("keychain", "no-token", f"Keychain에 {service}가 없음")
    monkeypatch.setattr(slack, "read_token", missing)
    assert bot.main(["run"]) == 0
    log = (tmp_path / "logs" / f"bot-{datetime.now().date().isoformat()}.log").read_text(encoding="utf-8")
    assert "dev.second-brain.personal.slack-bot" in log


def test_main_no_slack_sdk_exits_1(tmp_path, monkeypatch):
    import sb.messenger.slack as slack
    _slack_cfg(tmp_path, monkeypatch)
    monkeypatch.setattr(slack, "read_token", lambda service, run=None: "xoxx-t")
    monkeypatch.setattr(bot.SlackMessenger, "channel", lambda self: DM)

    def no_sdk(self):
        raise ImportError("No module named 'slack_sdk'")
    monkeypatch.setattr(bot.Bot, "run_forever", no_sdk)
    assert bot.main(["run"]) == 1


def test_connect_socket_without_sdk(monkeypatch):
    monkeypatch.setitem(sys.modules, "slack_sdk", None)  # import하면 ImportError
    with pytest.raises(ImportError):
        bot.connect_socket("xapp", lambda c, r: None, lambda s: None)


# ---- Task 7: doctor ----

import re  # noqa: E402

from fake_slack import ALL_SCOPES  # noqa: E402

BOT_TOKEN, APP_TOKEN = "xoxb-very-secret", "xapp-very-secret"


def run_doctor(w, scopes=ALL_SCOPES, tokens=None, loaded=True, sdk="3.48.0", access_ts=None, messenger=None):
    from sb.messenger.slack import SlackError
    tokens = {"dev.second-brain.personal.slack-bot": BOT_TOKEN,
              "dev.second-brain.personal.slack-app": APP_TOKEN} if tokens is None else tokens
    fake = FakeSlack(scopes=scopes)

    def reader(service, run=None):
        if service not in tokens:
            raise SlackError("keychain", "no-token", f"Keychain에 {service}가 없음")
        return tokens[service]
    if access_ts is not None:
        from sb.state import local_set
        local_set(w.cfg, bot.ACCESS_KEY, access_ts.isoformat(), w.sb_home)
    cfg = w.cfg if messenger is None else Config("personal", w.cfg.device, w.cfg.brain_root, messenger)
    lines = bot.doctor(cfg, token_reader=reader, api_factory=lambda token: fake.api, is_loaded=lambda label: loaded,
                       sdk_version=lambda: sdk, sb_home=w.sb_home, now=lambda: LATER)
    return lines, fake


def test_doctor_all_ok(world):
    lines, _ = run_doctor(world, access_ts=LATER - timedelta(minutes=30))
    assert lines and all(l.startswith("OK ") for l in lines), lines
    text = "\n".join(lines)
    assert BOT_TOKEN not in text and APP_TOKEN not in text
    assert DM in text and BOT_USER in text and "3.48.0" in text


def test_doctor_missing_scope(world):
    lines, _ = run_doctor(world, scopes=ALL_SCOPES - {"reactions:write"}, access_ts=LATER)
    [bad] = [l for l in lines if l.startswith("FAIL")]
    assert "reactions:write" in bad


def test_doctor_channel_scopes(world):
    lines, _ = run_doctor(world, scopes={"chat:write", "files:write", "reactions:read", "reactions:write",
                                         "channels:history"}, access_ts=LATER,
                          messenger={"type": "slack", "user": ME, "channel": "C123"})
    assert all(l.startswith("OK") for l in lines), lines


def test_doctor_no_token(world):
    lines, _ = run_doctor(world, tokens={"dev.second-brain.personal.slack-bot": BOT_TOKEN}, access_ts=LATER)
    bad = [l for l in lines if l.startswith("FAIL")]
    assert len(bad) == 1 and "dev.second-brain.personal.slack-app" in bad[0]


def test_doctor_not_slack(world):
    lines, _ = run_doctor(world, messenger={"type": "file", "dir": "/tmp/x"})
    assert len(lines) == 1 and lines[0].startswith("FAIL") and "slack" in lines[0]


def test_doctor_agent_sdk_access(world):
    lines, _ = run_doctor(world, loaded=False, sdk=None, access_ts=LATER - timedelta(hours=3))
    bad = [l for l in lines if l.startswith("FAIL")]
    assert len(bad) == 3
    assert any("LaunchAgent" in l for l in bad) and any("slack_sdk" in l for l in bad)
    assert any("접근" in l for l in bad)


def test_cli_bot_doctor(monkeypatch):
    from sb import cli
    seen = []
    monkeypatch.setattr(bot, "main", lambda args: seen.append(list(args)) or 0)
    assert cli.main(["bot", "doctor"]) == 0 and cli.main(["bot", "run"]) == 0
    assert seen == [["doctor"], ["run"]]
    assert cli.main(["bot", "nope"]) == 2


def test_manifest_matches_scopes():
    doc = (Path(__file__).parent.parent / "docs" / "notes" / "slack-setup.md").read_text(encoding="utf-8")
    manifest = json.loads(re.search(r"```json\n(.*?)\n```", doc, re.S).group(1))
    assert set(manifest["oauth_config"]["scopes"]["bot"]) == bot.required_scopes(None)
    assert manifest["settings"]["event_subscriptions"]["bot_events"] == ["message.im"]
    assert manifest["settings"]["socket_mode_enabled"] is True
    assert manifest["settings"]["interactivity"]["is_enabled"] is True
    home = manifest["features"]["app_home"]
    assert home["messages_tab_enabled"] is True and home["messages_tab_read_only_enabled"] is False
    for service in ("dev.second-brain.personal.slack-bot", "dev.second-brain.personal.slack-app"):
        assert f"-a second-brain -s {service} -w" in doc


# ---- 리뷰 1-3: 끝나지 못한 시도는 👀를 남기지 않는다 ----

def _fail_check(w):
    """✅를 달 때만 Slack 오류."""
    w.fake.hooks["reactions.add"] = lambda p: (w.fake.fail_next("reactions.add", "internal_error")
                                               if p["name"] == "white_check_mark" else None)


def _raise(exc):
    def f(*a, **kw):
        raise exc
    return f


# (지점, 준비) → 첫 시도는 결과 또는 예외로 끝나고, 👀도 ✅도 없다. 다시 하면 반영된다.
FAILURES = {
    "llm-failed": lambda w, mp, env: setattr(env, "llm", FakeLlm(error=LlmError("x"))),
    "skipped-access": lambda w, mp, env: setattr(env, "access_ok", lambda: False),
    "skipped-busy": lambda w, mp, env: acquire(w.cfg, "routine", ROUTINE_TTL, LATER, sleep=lambda s: None,
                                               sb_home=w.sb_home),
    "report-read-error": lambda w, mp, env: mp.setattr(bot, "find_by_message_ref", _raise(OSError("disk"))),
    "interpret-error": lambda w, mp, env: mp.setattr(bot, "interpret", _raise(RuntimeError("bug"))),
    "acquire-error": lambda w, mp, env: setattr(env, "acquire", _raise(OSError("disk"))),
    "lock-lost": lambda w, mp, env: mp.setattr(bot, "exclude_item", _raise(bot_lock_lost())),
    "applied-write-error": lambda w, mp, env: mp.setattr(bot, "append_jsonl", _raise(OSError("disk"))),
    "check-slack-error": lambda w, mp, env: _fail_check(w),
}


def bot_lock_lost():
    from sb.lock import LockLost
    return LockLost("다른 holder")


@pytest.mark.parametrize("point", list(FAILURES))
def test_failed_attempt_leaves_no_eyes(point, world, monkeypatch):
    w = world
    env = bot_env(w)
    held = FAILURES[point](w, monkeypatch, env)
    try:
        result = bot.process_reply(env, reply_of(w))
    except Exception:
        result = "raised"
    assert result in bot.RETRY_STATES + bot.PARK_STATES or result == "raised"
    assert w.fake.reactions(DM, w.reply_ts) == {}  # 👀가 남지 않는다
    monkeypatch.undo()
    w.fake.hooks.clear()
    if held is not None:
        held.release()
    assert bot.process_reply(bot_env(w), reply_of(w)) in bot.APPLIED_STATES  # 봇 다음 시도가 받는다
    assert w.fake.reactions(DM, w.reply_ts) == {"white_check_mark": [BOT_USER]}
    assert len(applied_rows(w)) == 1 and note_paths(w) == ["archive/노트1.md", "archive/노트2.md"]


# ---- 리뷰 1-4·2: 5분 재시도는 LLM 전에 막힌 것(접근·lock·일시적 Slack 오류)만 ----

def _hold_lock(w):
    return acquire(w.cfg, "routine", ROUTINE_TTL, LATER, sleep=lambda s: None, sb_home=w.sb_home)


def _setup_busy(w, b, mp):
    held = _hold_lock(w)
    return held.release


def _setup_access(w, b, mp):
    b.recheck = lambda: False
    return lambda: delattr(b, "recheck")


def _setup_llm(w, b, mp):
    b._llm.error = LlmError("사용량 한도")
    return lambda: setattr(b._llm, "error", None)


def _setup_slack(error):
    def f(w, b, mp):
        w.fake.fail_next("reactions.add", error)  # 👀 달기(LLM 전)에서
        return lambda: None
    return f


def _setup_exception(w, b, mp):
    mp.setattr(bot, "append_jsonl", _raise(OSError("disk")))  # LLM 뒤에서
    return mp.undo


# 끝 상태 → (첫 시도의 LLM 호출, 다음 tick에 다시 훑는가, 그때 LLM 호출)
END_STATES = {
    "applied": (None, 1, False, 0),
    "skipped-busy": (_setup_busy, 0, True, 1),
    "skipped-access": (_setup_access, 0, True, 1),
    "llm-failed": (_setup_llm, 1, False, 0),
    "slack-permanent": (_setup_slack("missing_scope"), 0, False, 0),
    "slack-transient": (_setup_slack("internal_error"), 0, True, 1),
    "exception": (_setup_exception, 1, False, 0),
}


@pytest.mark.parametrize("state,via", [(s_, v) for s_ in END_STATES for v in ("sweep", "event")
                                       if not (s_ == "exception" and v == "sweep")])
def test_retry_only_before_llm(state, via, world, monkeypatch):
    """한 답장에 대한 LLM 호출 수는 5분 재시도로 늘지 않는다. (sweep 안의 예외는 훑기 전체를 멈추는 넘긴 지적이라
    표에서 뺐다.)"""
    w = world
    setup, first_llm, retried, later_llm = END_STATES[state]
    clock = Clock(LATER)
    b = make_bot(w, [Access(OK, "ok")], clock=clock)
    undo = setup(w, b, monkeypatch) if setup else None
    b.tick()
    if via == "event":
        b._queue.queue.clear()  # 연결 때 훑기 대신 실시간 이벤트로 받는다
        b.enqueue(("reply", reply_of(w)))
    b.drain()
    assert b._llm.calls == first_llm
    if undo is not None:
        undo()
    clock.advance(5)
    b.tick()
    assert (b.pending() == [("sweep", None)]) is retried
    b.drain()
    assert b._llm.calls == first_llm + later_llm
    b._sweep_later()  # 다른 답장 때문에 다시 훑어도
    b.drain()
    assert b._llm.calls == first_llm + later_llm  # 이 답장의 LLM은 다시 부르지 않는다
    # 반영됨: 처음부터 또는 5분 재시도로. LLM 실패·영구 오류·예외는 봇이 접고 루틴 catch_up이 받는다
    assert (len(applied_rows(w)) == 1) is (state in ("applied", "skipped-busy", "skipped-access", "slack-transient"))


def test_parked_reply_goes_to_routine(world):
    """봇이 다시 하지 않는 답장(LLM 실패)은 루틴 catch_up이 받는다."""
    w = world
    b = make_bot(w, [Access(OK, "ok")])
    b._llm.error = LlmError("시간 초과")
    b.tick()
    b.drain()
    assert b.parked and applied_rows(w) == []
    result, _ = run_catch_up(w)
    assert result.counts["applied"] == 1


def test_edited_reply_is_not_parked(world):
    w = world
    b = make_bot(w, [Access(OK, "ok")])
    b._llm.error = LlmError("x")
    b.tick()
    b.drain()
    b._llm.error = None
    w.fake.find(DM, w.reply_ts)["text"] = "1번 제외. 틀림"  # 사용자가 고침
    b._sweep_later()
    b.drain()
    assert len(applied_rows(w)) == 1


# 리뷰 2-4: 👀를 단 쪽 × 끝 → 남는 👀
@pytest.mark.parametrize("eyes_by,end,eyes_left", [
    ("this", "applied", False),
    ("this", "llm-failed", False),
    ("this", "exception", False),
    ("other", "applied", False),  # ✅로 끝나면 남은 👀도 정리한다
    ("other", "llm-failed", True),
    ("other", "exception", True),
])
def test_eyes_removed_only_by_owner(eyes_by, end, eyes_left, world, monkeypatch):
    w = world
    if eyes_by == "other":  # 죽은 봇이 남긴 👀 → 루틴이 처리한다
        w.fake.api.call("reactions.add", channel=DM, timestamp=w.reply_ts, name="eyes")
    llm = FakeLlm(EXCLUDE_1_2, error=LlmError("x") if end == "llm-failed" else None)
    if end == "exception":
        monkeypatch.setattr(bot, "append_jsonl", _raise(OSError("disk")))
    ctx = routine_ctx(w, llm=llm)
    env = bot.Env(cfg=w.cfg, api=w.fake.api, holder="routine", llm=llm, now=lambda: LATER, log=lambda s: None,
                  device=w.cfg.device, store=ctx.store, lock=ctx.lock)
    try:
        try:
            bot.process_reply(env, reply_of(w))
        except OSError:
            pass
    finally:
        ctx.lock.release()
    assert ("eyes" in w.fake.reactions(DM, w.reply_ts)) is eyes_left


def test_no_retry_sweep_when_nothing_deferred(world):
    w = world
    clock = Clock(LATER)
    b = make_bot(w, [Access(OK, "ok")], clock=clock)
    b.tick()
    b.drain()
    assert len(applied_rows(w)) == 1 and not b.retry
    clock.advance(5)
    b.tick()
    assert b.pending() == []


def test_retry_sweep_not_doubled(world):
    w = world
    clock = Clock(LATER)
    b = make_bot(w, [Access(OK, "ok")], clock=clock)
    b.tick()
    b.retry = True
    clock.advance(5)
    b.tick()  # 연결 때 넣은 훑기가 아직 큐에 있다
    assert b.pending() == [("sweep", None)]


def test_other_bot_eyes_is_not_retried(world):
    """다른 봇이 처리 중(👀)인 답장은 미룸이 아니다 → 5분마다 다시 훑지 않는다."""
    w = world
    w.fake.api.call("reactions.add", channel=DM, timestamp=w.reply_ts, name="eyes")
    b = make_bot(w, [Access(OK, "ok")])
    b.tick()
    b.drain()
    assert not b.retry and applied_rows(w) == []


def test_main_doctor_without_messenger_says_missing(tmp_path, monkeypatch, capsys):
    """config.json에 messenger가 없으면(null) Slack 점검으로 빠지지 않고 설정이 없다고 안내한다."""
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path)))
    monkeypatch.setattr(bot, "LOG_DIR", tmp_path / "logs")
    assert bot.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert out.strip() == "FAIL 설정: config.json에 messenger 설정이 없음 (type slack 또는 works)"


def test_doctor_other_type_still_says_not_slack(world):
    lines, _ = run_doctor(world, messenger={"type": "file"})
    assert lines == ["FAIL 설정: config.json의 messenger.type이 slack이 아님"]
