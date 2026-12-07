from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from conftest import read_lines, write_cfg
from sb.config import SB_HOME
from sb.note import NoteCmd, UsageError, parse_args, run_note

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone(timedelta(hours=9)))
SID = "11111111-2222-3333-4444-555555555555"
ENV = {"CLAUDE_CODE_SESSION_ID": SID}
REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def brain(tmp_path):
    b = tmp_path / "brain"
    b.mkdir()
    return b


@pytest.fixture
def cfg_path(tmp_path, brain):
    return write_cfg(tmp_path)


def inbox(brain):
    return brain / "inbox" / f"{SID}.jsonl"


def test_decision_written(cfg_path, brain):
    code, out, err = run_note(["decision", "A안으로 감, 되돌리기 쉬워서"], ENV, "/w", NOW, cfg_path)
    assert (code, out, err) == (0, "sb-note: 기록됨\n", "")
    e = read_lines(inbox(brain))[-1]
    assert (e["kind"], e["note_kind"], e["text"], e["cwd"]) == ("note", "decision", "A안으로 감, 되돌리기 쉬워서", "/w")
    assert e["session_id"] == SID and "note_id" not in e and "transcript_path" not in e


def test_parse_decision():
    assert parse_args(["decision", "추천 수락"]) == NoteCmd("decision", "추천 수락", None)


def test_mark_requires_note_id():
    with pytest.raises(UsageError):
        parse_args(["mark", "중요"])


def test_mark_with_note_id(cfg_path, brain):
    assert parse_args(["mark", "중요", "--note", "n-42"]) == NoteCmd("mark", "중요", "n-42")
    run_note(["mark", "중요", "--note", "n-42"], ENV, "/w", NOW, cfg_path)
    assert read_lines(inbox(brain))[-1]["note_id"] == "n-42"


def test_note_flag_only_for_mark():
    with pytest.raises(UsageError):
        parse_args(["decision", "x", "--note", "n"])


@pytest.mark.parametrize("argv", [[], ["decision"], ["decision", ""], ["decision", "  "],
                                  ["decision", "a", "b"], ["mark", "x", "--note"], ["mark", "x", "--note", ""]])
def test_bad_usage(argv):
    with pytest.raises(UsageError):
        parse_args(argv)


def test_end_kind(cfg_path, brain):
    assert run_note(["end", "마무리"], ENV, "/w", NOW, cfg_path)[0] == 0
    assert read_lines(inbox(brain))[-1]["note_kind"] == "end"


def test_unknown_kind_exit_2(cfg_path, brain):
    code, out, err = run_note(["idea", "x"], ENV, "/w", NOW, cfg_path)
    assert code == 2 and out == "" and "사용법" in err
    assert not inbox(brain).exists()


def test_multiline_rejected():
    with pytest.raises(UsageError):
        parse_args(["scope", "a\nb"])


def test_no_session_id_exit_1(cfg_path, brain):
    code, out, err = run_note(["decision", "x"], {}, "/w", NOW, cfg_path)
    assert code == 1 and "기록됨" not in out and "CLAUDE_CODE_SESSION_ID" in err
    assert not (brain / "inbox").exists()


def test_bad_session_id_exit_1(cfg_path, brain):
    code, _, _ = run_note(["decision", "x"], {"CLAUDE_CODE_SESSION_ID": "../x"}, "/w", NOW, cfg_path)
    assert code == 1 and not (brain / "inbox").exists()


def test_no_config_exit_1(tmp_path):
    code, out, err = run_note(["decision", "x"], ENV, "/w", NOW, tmp_path / "none.json")
    assert code == 1 and "설정 파일" in err and "기록됨" not in out


def test_brain_missing_skips(cfg_path, brain):
    brain.rmdir()
    code, out, err = run_note(["decision", "x"], ENV, "/w", NOW, cfg_path)
    assert code == 0 and out.startswith("sb-note: 건너뜀 (저장소 없음") and not brain.exists()


def test_disabled_skips(cfg_path, brain):
    code, out, _ = run_note(["decision", "x"], {**ENV, "SB_DISABLE_HOOKS": "1"}, "/w", NOW, cfg_path)
    assert (code, out) == (0, "sb-note: 건너뜀 (수집 꺼짐)\n") and not inbox(brain).exists()


def test_disabled_in_run_dir(cfg_path, brain):
    code, out, _ = run_note(["decision", "x"], ENV, str(SB_HOME / "run"), NOW, cfg_path)
    assert out == "sb-note: 건너뜀 (수집 꺼짐)\n"


def test_write_failure_not_reported_as_written(cfg_path, brain, monkeypatch):
    import sb.inbox

    def boom(path, obj):
        raise OSError("disk full")
    monkeypatch.setattr(sb.inbox, "append_jsonl", boom)
    code, out, err = run_note(["decision", "x"], ENV, "/w", NOW, cfg_path)
    assert code == 1 and "기록됨" not in out and "기록 실패" in err


def test_secret_in_note_redacted(cfg_path, brain):
    run_note(["decision", "token=abc123 로 감"], ENV, "/w", NOW, cfg_path)
    assert read_lines(inbox(brain))[-1]["text"] == "token=[REDACTED] 로 감"


def test_bin_entry_point(tmp_path, cfg_path, brain):
    r = subprocess.run([str(REPO / "bin" / "sb-note"), "scope", "범위 좁힘"], capture_output=True, text=True,
                       env={"CLAUDE_CODE_SESSION_ID": SID, "SB_CONFIG": str(cfg_path), "HOME": str(tmp_path)},
                       cwd=str(tmp_path))
    assert (r.returncode, r.stdout) == (0, "sb-note: 기록됨\n")
    assert read_lines(inbox(brain))[-1]["note_kind"] == "scope"


def test_broken_config_says_broken(tmp_path):
    bad = tmp_path / "config.json"
    bad.write_text("{", encoding="utf-8")
    code, out, err = run_note(["decision", "x"], ENV, "/w", NOW, bad)
    assert code == 1 and "잘못되어" in err


def test_hook_spawned_session_note_skipped(cfg_path, brain):
    code, out, _ = run_note(["decision", "x"], {**ENV, "CLAUDE_HOOK_SPAWNED": "1"}, "/w", NOW, cfg_path)
    assert (code, out) == (0, "sb-note: 건너뜀 (수집 꺼짐)\n") and not inbox(brain).exists()


# --- PR #1 2차 리뷰: 멈춘 마운트·권한 오류에도 sb-note가 Bash 도구를 막거나 traceback을 내지 않는다 ---

@pytest.fixture
def stall_budget(monkeypatch):
    import sb.note as note
    import sb.session_start as ss
    monkeypatch.setattr(ss, "_workers", [])  # 남은 스레드가 다른 테스트의 reads_pending에 걸리지 않게
    monkeypatch.setattr(note, "NOTE_BUDGET", 0.1)
    return ss


def test_stalled_brain_check_fails_fast(cfg_path, brain, monkeypatch, stall_budget):
    import time
    real_is_dir = Path.is_dir

    def stalled(self):
        if self == brain:
            time.sleep(1.0)
        return real_is_dir(self)
    monkeypatch.setattr(Path, "is_dir", stalled)
    start = time.monotonic()
    code, out, err = run_note(["decision", "x"], ENV, "/w", NOW, cfg_path)
    assert time.monotonic() - start < 0.8
    assert code == 1 and out == "" and "기록됨" not in err
    assert err.startswith("sb-note: ") and str(brain) in err and "0.1초" in err
    assert stall_budget.reads_pending()


def test_stalled_write_fails_fast(cfg_path, brain, monkeypatch, stall_budget):
    import time

    import sb.note as note
    monkeypatch.setattr(note, "append_entry", lambda cfg, entry: time.sleep(1.0))
    start = time.monotonic()
    code, out, err = run_note(["decision", "x"], ENV, "/w", NOW, cfg_path)
    assert time.monotonic() - start < 0.8
    assert code == 1 and out == "" and err.startswith("sb-note: ") and str(brain) in err


def test_brain_check_permission_error_no_traceback(cfg_path, brain, monkeypatch, stall_budget):
    real_is_dir = Path.is_dir

    def denied(self):
        if self == brain:
            raise PermissionError(13, "Permission denied", str(brain))
        return real_is_dir(self)
    monkeypatch.setattr(Path, "is_dir", denied)
    code, out, err = run_note(["decision", "x"], ENV, "/w", NOW, cfg_path)
    assert code == 1 and out == ""
    assert "저장소를 확인하지 못함" in err and "PermissionError" in err and str(brain) in err
    assert not inbox(brain).exists()


def test_cli_note_exits_if_reads_pending(monkeypatch, capsys):
    """sb-note(bin/sb-note → cli.main(["note", ...]))도 남은 스레드를 기다리지 않고 os._exit로 끝낸다."""
    import sb.cli as cli
    seen = []
    monkeypatch.setattr(cli, "_exit_if_reads_pending", seen.append)
    assert cli.main(["note"]) == 2  # 사용법 오류
    assert seen == [2]
