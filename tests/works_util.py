"""Works 테스트 공통: brain(보고 1개, 새 노트 2개) + 가짜 Works(보고 원글·본문 답글·사용자 답장 하나)."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Optional

from fake_works import FakeWorks
from sb import bot
from sb.config import Config
from sb.lock import BOT_TTL, ROUTINE_TTL, acquire
from sb.messenger.works import WorksMessenger
from sb.messenger.works_link import WorksLink
from sb.messenger.works_msg import parse_key
from sb.notes import CreateOp, NoteStore
from sb.report import Report
from sb.routine import RunContext
from sb.state import read_json, state_dir, write_json
from test_bot import DATE, EXCLUDE_1_2, LATER, NOW, RUN, FakeLlm

WORKS_CONF = {"type": "works", "base": "https://works.example.invalid/v1.0/", "channel": "CH", "user": "UME",
              "sender": "USB"}


def make_world(tmp_path, *, rooms_known: bool = True, reply: Optional[str] = "1번 제외. 틀림 / 2번 제외"):
    cfg = Config("work", "mac-mini-user", tmp_path / "brain", WORKS_CONF)
    (cfg.brain_root / "state").mkdir(parents=True)
    store = NoteStore(cfg.brain_root, RUN, NOW)
    store.scan()
    report = Report(cfg, DATE, cfg.device, RUN)
    for i in (1, 2):
        report.add("extract", store.create(CreateOp("lesson", f"노트{i}", "s", "b\n", {}, "r")), f"이유{i}")
    report.write()
    fake = FakeWorks()
    sb_home = tmp_path / "sbhome"
    m = WorksMessenger(cfg, api=fake.api, wallclock=fake.now, sleep=fake.advance, sb_home=sb_home)
    parent_key = m.send_text("📒 보고")
    m.send_text("본문", thread=parent_key, mention=False)
    room = m.thread_room(parent_key)
    report.add_message_ref(parent_key, room if rooms_known else None)
    if not rooms_known:
        m = WorksMessenger(cfg, api=fake.api, wallclock=fake.now, sleep=fake.advance, sb_home=sb_home)
    parent_id = parse_key(parent_key)[2]
    w = SimpleNamespace(cfg=cfg, fake=fake, m=m, parent_key=parent_key, parent_id=parent_id, room=room,
                        sb_home=sb_home, tmp=tmp_path, reply_id=None)
    if reply is not None:
        msg = fake.says(reply, thread=parent_id)
        w.reply_id = int(msg["messageId"])
    fake.advance(5)
    return w


def make_link(w) -> WorksLink:
    return WorksLink(w.m, w.cfg, device=w.cfg.device, log=lambda s: None)


def works_env(w, llm=None, access=True, device=None):
    link = make_link(w)
    if device:
        link.device = device
    return bot.Env(cfg=w.cfg, api=None, holder="bot", llm=llm or FakeLlm(EXCLUDE_1_2), now=lambda: LATER,
                   log=lambda s: None, device=w.cfg.device, access_ok=lambda: access,
                   acquire=lambda: acquire(w.cfg, "bot", BOT_TTL, LATER, sleep=lambda s: None, sb_home=w.sb_home),
                   link=link)


def works_reply(w):
    (r,) = make_link(w).pending(w.parent_key)
    return r


def applied_rows(w):
    return bot.applied_rows(w.cfg)


def lock_held(w) -> bool:
    return (state_dir(w.cfg) / "lock").exists()


def run_works_catch_up(w, llm=None):
    lock = acquire(w.cfg, "routine", ROUTINE_TTL, LATER, sleep=lambda s: None, sb_home=w.sb_home)
    store = NoteStore(w.cfg.brain_root, "20261207T200000-mac-mini-user", LATER)
    store.scan()
    report = Report(w.cfg, DATE, w.cfg.device, "20261207T200000-mac-mini-user")
    logs: list = []
    ctx = RunContext(w.cfg, LATER, DATE, "20261207T200000-mac-mini-user", store, report, lock, w.m,
                     llm or FakeLlm(EXCLUDE_1_2), logs.append)
    try:
        return bot.catch_up(ctx), ctx
    finally:
        lock.release()


def drop_thread_rooms(w) -> None:
    path = state_dir(w.cfg) / "reports" / f"{DATE}.json"
    data = read_json(path)
    data["thread_rooms"] = {}
    write_json(path, data)
