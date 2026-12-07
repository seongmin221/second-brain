from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from conftest import read_lines
from sb.config import Config
from sb.inbox import append_entry, make_entry

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone(timedelta(hours=9)))


def test_make_entry_fields(tmp_path):
    cfg = Config("personal", "macbook-air", tmp_path, None)
    e = make_entry(cfg, "user", "s-1", "/w", NOW, transcript_path="/t.jsonl", text="안녕")
    assert e == {"v": 1, "ts": "2026-12-05T10:00:00+09:00", "session_id": "s-1", "device": "macbook-air",
                 "cwd": "/w", "kind": "user", "transcript_path": "/t.jsonl", "text": "안녕"}


def test_make_entry_without_transcript(tmp_path):
    e = make_entry(Config("personal", "m", tmp_path, None), "note", "s-1", "/w", NOW, note_kind="end")
    assert "transcript_path" not in e and e["note_kind"] == "end"


def test_append_entry_one_line_per_call(tmp_path):
    cfg = Config("personal", "m", tmp_path, None)
    e = make_entry(cfg, "user", "s-1", "/w", NOW, text="a")
    assert append_entry(cfg, e) == tmp_path / "inbox" / "s-1.jsonl"
    append_entry(cfg, e)
    assert len(read_lines(tmp_path / "inbox" / "s-1.jsonl")) == 2


def test_append_entry_brain_missing(tmp_path):
    cfg = Config("personal", "m", tmp_path / "gone", None)
    assert append_entry(cfg, make_entry(cfg, "user", "s-1", "/w", NOW, text="a")) is None
    assert not (tmp_path / "gone").exists()


def test_append_entry_bad_session(tmp_path):
    cfg = Config("personal", "m", tmp_path, None)
    with pytest.raises(ValueError):
        append_entry(cfg, make_entry(cfg, "user", "../x", "/w", NOW, text="a"))
