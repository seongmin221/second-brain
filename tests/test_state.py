from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from sb.config import Config
from sb.state import (LastRun, StateError, local_get, local_set, new_run_id, newer_than_me, once_per_day,
                      parse_version, read_json, read_last_run, ran_today, write_json, write_last_run)

KST = timezone(timedelta(hours=9))


def _cfg(tmp_path, purpose="personal"):
    return Config(purpose, "mac-mini-seongmin", tmp_path / "brain", None)


def _lr(date="2026-12-07", status="ok", ver="0.2.0"):
    return LastRun(date, "mac-mini-seongmin", ver, "r1", "2026-12-07T09:30:00+09:00",
                   "2026-12-07T09:31:00+09:00", status, None if status == "ok" else "extract")


def test_parse_version():
    assert parse_version("0.2.0") == (0, 2, 0)
    assert parse_version("0.10.0") > parse_version("0.9.9")
    with pytest.raises(ValueError):
        parse_version("x.1")


def test_last_run_roundtrip(tmp_path):
    cfg = _cfg(tmp_path)
    assert read_last_run(cfg) is None
    write_last_run(cfg, _lr())
    assert read_last_run(cfg).status == "ok"
    assert read_last_run(cfg) == _lr()
    assert json.loads((tmp_path / "brain" / "state" / "last-run.json").read_text())["v"] == 1


def test_ran_today():
    assert ran_today(_lr(), "2026-12-07") is True
    assert ran_today(_lr(status="failed"), "2026-12-07") is False
    assert ran_today(_lr(date="2026-12-06"), "2026-12-07") is False
    assert ran_today(None, "2026-12-07") is False


def test_newer_than_me():
    assert newer_than_me(_lr(ver="0.3.0"), "0.2.0") is True
    assert newer_than_me(_lr(ver="0.2.0"), "0.2.0") is False
    assert newer_than_me(_lr(ver="0.1.9"), "0.2.0") is False
    assert newer_than_me(_lr(ver="abc"), "0.2.0") is False
    assert newer_than_me(None, "0.2.0") is False


def test_read_json_broken_raises(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{")
    with pytest.raises(StateError):
        read_json(p)
    p.write_text("[1]")
    with pytest.raises(StateError):
        read_json(p)
    assert read_json(tmp_path / "none.json") is None


def test_write_json_format(tmp_path):
    p = tmp_path / "a" / "b.json"
    write_json(p, {"k": "한글"})
    text = p.read_text(encoding="utf-8")
    assert "한글" in text and text.endswith("\n") and read_json(p) == {"k": "한글"}


def test_local_markers(tmp_path):
    home = tmp_path / "sbh"
    cfg = _cfg(tmp_path)
    assert local_get(cfg, "done", home) is None
    local_set(cfg, "done", "2026-12-07", home)
    assert local_get(cfg, "done", home) == "2026-12-07"
    assert (home / "state" / "personal" / "done").exists()
    assert local_get(_cfg(tmp_path, "work"), "done", home) is None


def test_local_clear(tmp_path):
    from sb.state import local_clear
    home = tmp_path / "sbh"
    cfg = _cfg(tmp_path)
    local_clear(cfg, "x", home)  # 없어도 오류 없음
    local_set(cfg, "x", "1", home)
    local_clear(cfg, "x", home)
    assert local_get(cfg, "x", home) is None


def test_once_per_day(tmp_path):
    home = tmp_path / "sbh"
    cfg = _cfg(tmp_path)
    assert once_per_day(cfg, "old-version", "2026-12-07", home) is True
    assert once_per_day(cfg, "old-version", "2026-12-07", home) is False
    assert once_per_day(cfg, "old-version", "2026-12-08", home) is True
    assert once_per_day(cfg, "upload-stuck", "2026-12-08", home) is True


def test_run_id(tmp_path):
    now = datetime(2026, 12, 7, 9, 30, 0, tzinfo=KST)
    assert new_run_id(_cfg(tmp_path), now) == "20261207T093000-mac-mini-seongmin"
