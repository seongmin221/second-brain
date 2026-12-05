from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import load_fixture, read_lines, write_cfg
from sb.config import SB_HOME
from sb.hooks import collection_disabled, run_hook

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone(timedelta(hours=9)))
SID = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def brain(tmp_path):
    b = tmp_path / "brain"
    b.mkdir()
    return b


@pytest.fixture
def cfg_path(tmp_path, brain):
    return write_cfg(tmp_path)


@pytest.fixture
def log_dir(tmp_path):
    return tmp_path / "logs"


def inbox(brain, sid=SID):
    return brain / "inbox" / f"{sid}.jsonl"


def errors(log_dir):
    p = log_dir / "hook-errors.log"
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


def prompt_payload(**kw):
    return {**load_fixture("user_prompt_submit"), **kw}


# --- user-prompt ---

def test_user_prompt_appends_inbox(cfg_path, brain, log_dir):
    payload = prompt_payload(prompt="token=abcd1234 확인\n```\nx\n```")
    assert run_hook("user-prompt", json.dumps(payload), {}, NOW, cfg_path, log_dir) == ""
    e = read_lines(inbox(brain))[0]
    assert e["kind"] == "user" and e["v"] == 1 and e["device"] == "macbook-air"
    assert e["text"] == "token=[REDACTED] 확인\n[코드 1줄 생략]"
    assert e["ts"] == "2026-12-05T10:00:00+09:00" and e["cwd"] == payload["cwd"]
    assert e["session_id"] == SID and e["transcript_path"] == payload["transcript_path"]


def test_two_prompts_two_lines(cfg_path, brain, log_dir):
    for t in ("하나", "둘"):
        run_hook("user-prompt", json.dumps(prompt_payload(prompt=t)), {}, NOW, cfg_path, log_dir)
    assert [e["text"] for e in read_lines(inbox(brain))] == ["하나", "둘"]


def test_empty_prompt_skipped(cfg_path, brain, log_dir):
    run_hook("user-prompt", json.dumps(prompt_payload(prompt="  ")), {}, NOW, cfg_path, log_dir)
    assert not inbox(brain).exists()


def test_disabled_by_env(cfg_path, brain, log_dir):
    run_hook("user-prompt", json.dumps(prompt_payload()), {"SB_DISABLE_HOOKS": "1"}, NOW, cfg_path, log_dir)
    assert not inbox(brain).exists()


def test_disabled_in_run_dir(cfg_path, brain, log_dir):
    payload = prompt_payload(cwd=str(SB_HOME / "run"))
    run_hook("user-prompt", json.dumps(payload), {}, NOW, cfg_path, log_dir)
    assert not inbox(brain).exists()


def test_collection_disabled_rules(tmp_path):
    home = tmp_path / ".second-brain"
    assert collection_disabled({"SB_DISABLE_HOOKS": "1"}, "/w", home)
    assert collection_disabled({}, str(home / "run" / "x"), home)
    assert collection_disabled({}, str(home), home)
    assert not collection_disabled({}, "/w", home)
    assert not collection_disabled({}, str(tmp_path / ".second-brain-other"), home)
    assert not collection_disabled({"SB_DISABLE_HOOKS": "0"}, "/w", home)


def test_brain_missing_writes_nothing(tmp_path, cfg_path, brain, log_dir):
    brain.rmdir()
    run_hook("user-prompt", json.dumps(prompt_payload()), {}, NOW, cfg_path, log_dir)
    assert not brain.exists() and errors(log_dir) == []


def test_bad_json_is_swallowed(cfg_path, log_dir):
    assert run_hook("user-prompt", "{", {}, NOW, cfg_path, log_dir) == ""
    lines = errors(log_dir)
    assert len(lines) == 1 and "user-prompt" in lines[0]


def test_missing_config_is_silent(tmp_path, log_dir):
    assert run_hook("user-prompt", json.dumps(prompt_payload()), {}, NOW, tmp_path / "none.json", log_dir) == ""
    assert errors(log_dir) == []


def test_bad_session_id_not_written(cfg_path, brain, log_dir):
    run_hook("user-prompt", json.dumps(prompt_payload(session_id="../x")), {}, NOW, cfg_path, log_dir)
    assert not (brain / "inbox").exists() or list((brain / "inbox").iterdir()) == []
    assert len(errors(log_dir)) == 1


def test_unknown_event_returns_empty(cfg_path, brain, log_dir):
    assert run_hook("nope", json.dumps(prompt_payload()), {}, NOW, cfg_path, log_dir) == ""
    assert not inbox(brain).exists()
