from __future__ import annotations

from datetime import timedelta

import pytest

import sb.bot as bot
from conftest import write_cfg
from sb.config import load_config
from sb.drive import OK, PENDING, Access
from sb.messenger.works_api import WorksError, read_fault
from sb.state import local_get
from test_bot import EXCLUDE_1_2, LATER, FakeLlm
from works_util import WORKS_CONF, applied_rows, make_link, make_world


class Clock:
    """봇 시계(datetime)와 가짜 Works 시계(epoch 초)를 같이 민다."""

    def __init__(self, fake, start=LATER):
        self.fake = fake
        self.t = start

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += timedelta(seconds=seconds)
        self.fake.advance(seconds)


@pytest.fixture
def works_bot_world(tmp_path):
    def make(accesses, write_probe=None):
        w = make_world(tmp_path)
        w.clock = Clock(w.fake)
        seq = list(accesses)

        def access(cfg, now, sb_home):
            return seq.pop(0) if len(seq) > 1 else seq[0]
        b = bot.WorksBot(w.cfg, w.m, link=make_link(w), access=access,
                         write_probe=write_probe or (lambda cfg, now, sb_home: None), llm=FakeLlm(EXCLUDE_1_2),
                         clock=w.clock, sleep=lambda s: None, sb_home=w.sb_home, log=lambda s: None,
                         probe_budget=1.0)
        return b, w
    return make


def test_bot_polls_only_while_accessible(works_bot_world):
    b, w = works_bot_world([Access(OK, "ok"), Access(PENDING, "x")])
    b.tick()
    b.drain()
    assert len(applied_rows(w)) == 1  # 들어올 때 sweep으로 반영
    w.clock.advance(bot.ACCESS_WINDOW + 60)  # 마지막 ok 뒤 접근 창이 지남(probe는 PENDING)
    b.tick()
    n = len(w.fake.calls)
    w.clock.advance(30)
    b.tick()
    assert [c for c in w.fake.calls[n:] if c[0] == "list"] == []
    assert b.active is False


def test_bot_probe_every_five_minutes(works_bot_world):
    probes = []
    b, w = works_bot_world([Access(OK, "ok")], write_probe=lambda *a: probes.append(1))
    for _ in range(10):
        b.tick()
        w.clock.advance(30)
    assert len(probes) == 1
    b.tick()
    assert len(probes) == 2


def test_bot_new_reply_within_one_round(works_bot_world):
    b, w = works_bot_world([Access(OK, "ok")])
    b.tick()
    b.drain()
    w.fake.says("2번 제외", thread=w.parent_id)
    w.clock.advance(30)
    b.tick()
    b.drain()
    assert len(applied_rows(w)) == 2


def test_bot_retries_deferred_on_probe_tick(works_bot_world, monkeypatch):
    b, w = works_bot_world([Access(OK, "ok")])
    calls = {"n": 0}
    real = bot.try_reply

    def flaky(env, reply):
        calls["n"] += 1
        if calls["n"] <= 2:  # 들어올 때 훑기와 첫 바퀴가 같은 답장을 본다
            return "skipped-busy"
        return real(env, reply)
    monkeypatch.setattr(bot, "try_reply", flaky)
    b.tick()
    b.drain()
    assert applied_rows(w) == [] and b.retry
    for _ in range(10):  # 다음 probe tick(5분)에 다시 훑는다
        w.clock.advance(30)
        b.tick()
        b.drain()
    assert len(applied_rows(w)) == 1


def test_bot_answer_job(works_bot_world):
    b, w = works_bot_world([Access(OK, "ok")])
    b.enqueue(("answer", make_link(w).pending(w.parent_key)[0]))  # 질문이 아닌 글 → ignored, 멈추지 않음
    b.drain()


@pytest.fixture
def work_cfg_env(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path, purpose="work", messenger=WORKS_CONF)))
    monkeypatch.setattr(bot, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(bot, "SB_HOME", tmp_path / "sbhome")
    return load_config(tmp_path / "config.json"), tmp_path / "sbhome"


def test_main_without_token_exits_zero_and_records_fault(work_cfg_env, monkeypatch):
    cfg, sb_home = work_cfg_env

    def fake_no_token(service, run=None):
        raise WorksError("keychain", "no-token")
    monkeypatch.setattr("sb.messenger.works.read_token", fake_no_token)
    assert bot.main(["run"]) == 0 and read_fault(cfg, sb_home)["kind"] == "no-token"


def test_main_works_runs_works_bot(work_cfg_env, monkeypatch):
    seen = []
    monkeypatch.setattr("sb.messenger.works.read_token", lambda service, run=None: "t")
    monkeypatch.setattr(bot.WorksBot, "run_forever", lambda self: seen.append(type(self).__name__) or 0)
    assert bot.main(["run"]) == 1 and seen == ["WorksBot"]


def test_bot_access_marker_shared_with_slack(works_bot_world):
    b, w = works_bot_world([Access(OK, "ok")])
    b.tick()
    assert local_get(w.cfg, bot.ACCESS_KEY, w.sb_home)
