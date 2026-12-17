from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import sb.bot as bot
from conftest import write_cfg
from fake_works import FakeWorks
from sb import works_cli
from sb.config import Config
from sb.messenger.works import WorksMessenger
from sb.messenger.works_api import WorksApi, WorksError, record_fault
from sb.state import local_set
from works_util import WORKS_CONF

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 16, 10, 0, tzinfo=KST)


class DoctorWorld:
    def __init__(self, tmp_path):
        self.fake = FakeWorks(token="t" * 472)
        self.cfg = Config("work", "mac-mini-user", tmp_path / "brain", WORKS_CONF)
        self.sb_home = tmp_path / "sbhome"
        self.token = self.fake.token
        local_set(self.cfg, bot.ACCESS_KEY, NOW.isoformat(), self.sb_home)

    @property
    def kw(self):
        fake = self.fake
        return {"cfg": self.cfg, "token_reader": lambda service: self.token,
                "api_factory": lambda base, token: WorksApi(fake.base, lambda: token, opener=fake.http,
                                                            clock=fake.now, sleep=fake.advance),
                "is_loaded": lambda label: True, "sb_home": self.sb_home, "now": lambda: NOW}

    def with_token(self, token):
        self.token = self.fake.token = token
        return self

    def without_member(self, uid):
        self.fake.members_list = [m for m in self.fake.members_list if m["userId"] != uid]
        return self


@pytest.fixture
def works_doctor_world(tmp_path):
    return DoctorWorld(tmp_path)


def test_doctor_ok_and_sends_nothing(works_doctor_world):
    lines = works_cli.doctor(**works_doctor_world.kw)
    assert all(l.startswith("OK") for l in lines), lines
    assert works_doctor_world.fake.ops() == ["members"]
    assert not any(works_doctor_world.token in l for l in lines)


def test_doctor_short_token_and_missing_member(works_doctor_world):
    w = works_doctor_world.with_token("x" * 128).without_member("USB")
    bad = [l for l in works_cli.doctor(**w.kw) if l.startswith("FAIL")]
    assert any("잘렸을 수 있음" in l for l in bad) and any("멤버" in l for l in bad)


def test_doctor_shows_fault_and_how_to_fix(works_doctor_world):
    w = works_doctor_world
    record_fault(w.cfg, WorksError("list", "auth", 401, "no"), NOW, w.sb_home)
    w.token = "t" * 480  # 아직 고치지 않은 토큰
    bad = [l for l in works_cli.doctor(**w.kw) if l.startswith("FAIL")]
    assert any("auth" in l and "security add-generic-password -U -a second-brain -s "
               "dev.second-brain.work.works-msg" in l and "sb install" in l for l in bad)


def test_doctor_clears_fault_after_token_fixed(works_doctor_world):
    from sb.messenger.works_api import read_fault
    w = works_doctor_world
    record_fault(w.cfg, WorksError("list", "auth", 401, "no"), NOW, w.sb_home)
    lines = works_cli.doctor(**w.kw)
    assert all(l.startswith("OK") for l in lines) and read_fault(w.cfg, w.sb_home) is None


def test_doctor_missing_fields(works_doctor_world):
    w = works_doctor_world
    w.cfg = Config("work", "d", w.cfg.brain_root, {"type": "works", "channel": "CH"})
    lines = works_cli.doctor(**w.kw)
    assert lines[0].startswith("FAIL") and "base" in lines[0] and "sender" in lines[0]


def test_bot_doctor_routes_to_works(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path, purpose="work", messenger=WORKS_CONF)))
    monkeypatch.setattr(works_cli, "doctor", lambda cfg: ["OK works"])
    assert bot.main(["doctor"]) == 0 and "OK works" in capsys.readouterr().out


@pytest.fixture
def works_cli_world(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path, purpose="work", messenger=WORKS_CONF)))
    fake = FakeWorks()
    log_dir = tmp_path / "logs"
    monkeypatch.setattr(bot, "LOG_DIR", log_dir)
    monkeypatch.setattr(works_cli, "make_messenger",
                        lambda cfg: WorksMessenger(cfg, api=fake.api, wallclock=fake.now, sleep=fake.advance,
                                                   sb_home=tmp_path / "sbh"))
    return SimpleNamespace(fake=fake, log_dir=log_dir, tmp=tmp_path)


def test_send_test_needs_yes(works_cli_world, capsys):
    assert works_cli.main(["send-test"]) == 2 and works_cli_world.fake.sent() == []
    assert works_cli.main(["send-test", "--yes"]) == 0 and len(works_cli_world.fake.sent()) == 1
    assert works_cli_world.fake.sent()[0]["content"].startswith("@이름UME\nsecond-brain 시험 글 (")
    assert "CH" not in capsys.readouterr().out


def test_members_prints_ids_without_logging(works_cli_world, capsys):
    assert works_cli.main(["members"]) == 0
    out = capsys.readouterr().out
    assert "UME\t나" in out and "USB\t봇계정" in out
    assert not works_cli_world.log_dir.exists() or not any(works_cli_world.log_dir.glob("*"))


def test_usage(works_cli_world):
    assert works_cli.main([]) == 2 and works_cli.main(["nope"]) == 2


def test_cli_dispatches_works(monkeypatch):
    from sb import cli
    seen = []
    monkeypatch.setattr(works_cli, "main", lambda args: seen.append(args) or 0)
    assert cli.main(["works", "members"]) == 0 and seen == [["members"]]
