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


# --- stop ---

def stop_payload(**kw):
    return {**load_fixture("stop"), **kw}


def test_stop_records_last_message(cfg_path, brain, log_dir):
    p = stop_payload(last_assistant_message="결론은 A다.\n```py\nx=1\n```\nsk-ant-" + "k" * 30)
    assert run_hook("stop", json.dumps(p), {}, NOW, cfg_path, log_dir) == ""
    e = read_lines(inbox(brain))[-1]
    assert e["kind"] == "assistant" and e["source"] == "hook"
    assert e["text"] == "결론은 A다.\n[코드 1줄 생략]\n[REDACTED]"


@pytest.mark.parametrize("msg", ["", "   ", None])
def test_stop_empty_message_skipped(cfg_path, brain, log_dir, msg):
    p = stop_payload(last_assistant_message=msg)
    run_hook("stop", json.dumps(p), {}, NOW, cfg_path, log_dir)
    assert not inbox(brain).exists() and errors(log_dir) == []


def test_stop_missing_field_skipped(cfg_path, brain, log_dir):
    p = stop_payload()
    del p["last_assistant_message"]
    run_hook("stop", json.dumps(p), {}, NOW, cfg_path, log_dir)
    assert not inbox(brain).exists()


def test_stop_disabled_by_env(cfg_path, brain, log_dir):
    run_hook("stop", json.dumps(stop_payload()), {"SB_DISABLE_HOOKS": "1"}, NOW, cfg_path, log_dir)
    assert not inbox(brain).exists()


# --- post-tool-use: AskUserQuestion ---

def ask_payload():
    return load_fixture("post_tool_use_ask")


def test_ask_user_question_recorded(cfg_path, brain, log_dir):
    assert run_hook("post-tool-use", json.dumps(ask_payload()), {}, NOW, cfg_path, log_dir) == ""
    e = read_lines(inbox(brain))[-1]
    assert e["kind"] == "qa"
    assert e["items"] == [{"question": "오늘 점심으로 어떤 걸 먹고 싶으세요?", "header": "점심 메뉴",
                           "options": ["한식", "양식"], "multi": False, "answer": "한식"}]
    assert "raw_response" not in e


def test_ask_multi_select(cfg_path, brain, log_dir):
    p = ask_payload()
    q = p["tool_input"]["questions"][0]["question"]
    for part in ("tool_input", "tool_response"):
        p[part]["questions"][0]["multiSelect"] = True
        p[part]["answers"] = {q: "한식, 양식"}
    run_hook("post-tool-use", json.dumps(p), {}, NOW, cfg_path, log_dir)
    item = read_lines(inbox(brain))[-1]["items"][0]
    assert item["multi"] is True and item["answer"] == "한식, 양식"


def test_ask_answer_from_tool_input_when_response_lacks_it(cfg_path, brain, log_dir):
    p = ask_payload()
    del p["tool_response"]["answers"]
    run_hook("post-tool-use", json.dumps(p), {}, NOW, cfg_path, log_dir)
    assert read_lines(inbox(brain))[-1]["items"][0]["answer"] == "한식"


def test_ask_answer_missing_keeps_raw(cfg_path, brain, log_dir):
    p = ask_payload()
    p["tool_input"].pop("answers")
    p["tool_response"] = "User declined token=abc123"
    run_hook("post-tool-use", json.dumps(p), {}, NOW, cfg_path, log_dir)
    e = read_lines(inbox(brain))[-1]
    assert e["items"][0]["answer"] is None
    assert e["raw_response"] == "User declined token=[REDACTED]"


def test_ask_annotation_notes_recorded(cfg_path, brain, log_dir):
    p = ask_payload()
    q = p["tool_input"]["questions"][0]["question"]
    p["tool_response"]["annotations"] = {q: {"notes": "점심은 가볍게. password=abc", "preview": "x"}}
    run_hook("post-tool-use", json.dumps(p), {}, NOW, cfg_path, log_dir)
    item = read_lines(inbox(brain))[-1]["items"][0]
    assert item["notes"] == "점심은 가볍게. password=[REDACTED]"


def test_ask_empty_annotations_no_notes_key(cfg_path, brain, log_dir):
    run_hook("post-tool-use", json.dumps(ask_payload()), {}, NOW, cfg_path, log_dir)
    assert "notes" not in read_lines(inbox(brain))[-1]["items"][0]


def test_ask_secret_in_answer_redacted(cfg_path, brain, log_dir):
    p = ask_payload()
    q = p["tool_input"]["questions"][0]["question"]
    p["tool_response"]["answers"] = {q: "ghp_" + "a" * 36}
    run_hook("post-tool-use", json.dumps(p), {}, NOW, cfg_path, log_dir)
    assert read_lines(inbox(brain))[-1]["items"][0]["answer"] == "[REDACTED]"


def test_other_tool_ignored(cfg_path, brain, log_dir):
    p = {**ask_payload(), "tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": {"stdout": ""}}
    assert run_hook("post-tool-use", json.dumps(p), {}, NOW, cfg_path, log_dir) == ""
    assert not inbox(brain).exists()


# --- post-tool-use: Read ---

def read_payload(file_path):
    p = load_fixture("post_tool_use_read")
    p["tool_input"] = {"file_path": str(file_path)}
    return p


def write_note(path, note_id):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nid: {note_id}\n---\n본문\n", encoding="utf-8")
    return path


def test_read_hook_end_to_end(cfg_path, brain, log_dir):
    n = write_note(brain / "base" / "a.md", "n-7")
    assert run_hook("post-tool-use", json.dumps(read_payload(n)), {}, NOW, cfg_path, log_dir) == ""
    assert read_lines(brain / "usage" / "personal-macbook-air.jsonl") == [
        {"ts": "2026-12-05T10:00:00+09:00", "id": "n-7", "event": "read"}]
    assert not (brain / "inbox").exists()


def test_read_hook_brain_missing(tmp_path, cfg_path, brain, log_dir):
    other = write_note(tmp_path / "elsewhere" / "base" / "a.md", "n-8")
    import shutil
    shutil.rmtree(brain)
    run_hook("post-tool-use", json.dumps(read_payload(other)), {}, NOW, cfg_path, log_dir)
    assert not brain.exists() and errors(log_dir) == []


def test_read_hook_disabled(cfg_path, brain, log_dir):
    n = write_note(brain / "base" / "a.md", "n-7")
    run_hook("post-tool-use", json.dumps(read_payload(n)), {"SB_DISABLE_HOOKS": "1"}, NOW, cfg_path, log_dir)
    assert not (brain / "usage").exists()


# --- session-start ---

def start_payload(**kw):
    return {**load_fixture("session_start_startup"), **kw}


def test_session_start_json(cfg_path, brain, log_dir):
    from sb.session_start import SB_GUIDE
    out = json.loads(run_hook("session-start", json.dumps(start_payload()), {}, NOW, cfg_path, log_dir))
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert out["hookSpecificOutput"]["additionalContext"] == SB_GUIDE
    assert "systemMessage" not in out


def test_session_start_system_message(cfg_path, brain, log_dir):
    brain.rmdir()
    out = json.loads(run_hook("session-start", json.dumps(start_payload(source="resume")), {}, NOW, cfg_path, log_dir))
    assert "수집·사용 기록을 건너뜀" in out["systemMessage"]


def test_session_start_disabled_still_guides(cfg_path, brain, log_dir):
    out = json.loads(run_hook("session-start", json.dumps(start_payload()), {"SB_DISABLE_HOOKS": "1"}, NOW, cfg_path, log_dir))
    assert "수집이 꺼져 있다" in out["hookSpecificOutput"]["additionalContext"]


def test_session_start_on_exception_still_guide(cfg_path, brain, log_dir, monkeypatch):
    import sb.hooks
    from sb.session_start import SB_GUIDE

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(sb.hooks, "build_context", boom)
    out = json.loads(run_hook("session-start", json.dumps(start_payload()), {}, NOW, cfg_path, log_dir))
    assert out["hookSpecificOutput"]["additionalContext"] == SB_GUIDE
    assert len(errors(log_dir)) == 1


def test_session_start_bad_input_still_guide(cfg_path, log_dir):
    out = json.loads(run_hook("session-start", "{", {}, NOW, cfg_path, log_dir))
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"


def test_session_start_broken_config_says_why(tmp_path, log_dir):
    bad = tmp_path / "config.json"
    bad.write_text("{", encoding="utf-8")
    out = json.loads(run_hook("session-start", json.dumps(start_payload()), {}, NOW, bad, log_dir))
    assert "설정 파일을 읽지 못함" in out["systemMessage"]


def test_ask_non_string_fields_still_recorded(cfg_path, brain, log_dir):
    p = ask_payload()
    p["tool_input"]["questions"][0]["header"] = None
    p["tool_input"]["questions"][0]["options"][0]["label"] = None
    run_hook("post-tool-use", json.dumps(p), {}, NOW, cfg_path, log_dir)
    item = read_lines(inbox(brain))[-1]["items"][0]
    assert item["header"] == "" and item["options"][0] == "" and item["answer"] == "한식"


def test_bin_hook_non_utf8_locale(tmp_path, cfg_path, brain):
    import subprocess
    repo = Path(__file__).resolve().parent.parent
    env = {"LC_ALL": "en_US.ISO8859-1", "HOME": str(tmp_path), "SB_CONFIG": str(cfg_path)}
    r = subprocess.run([str(repo / "bin" / "sb"), "hook", "session-start"], input=json.dumps(start_payload()).encode("utf-8"),
                       capture_output=True, env=env)
    assert r.returncode == 0, r.stderr
    assert "## Second Brain" in json.loads(r.stdout.decode("utf-8"))["hookSpecificOutput"]["additionalContext"]
    r = subprocess.run([str(repo / "bin" / "sb"), "hook", "user-prompt"],
                       input=json.dumps(prompt_payload(prompt="한글 질문"), ensure_ascii=False).encode("utf-8"),
                       capture_output=True, env=env)
    assert r.returncode == 0 and read_lines(inbox(brain))[-1]["text"] == "한글 질문"


# --- 다른 hook이 떼어 낸 claude -p(log-conversation 등)는 수집하지 않는다 ---

def test_collection_disabled_for_hook_spawned_session(tmp_path):
    assert collection_disabled({"CLAUDE_HOOK_SPAWNED": "1"}, "/w", tmp_path / ".second-brain")
    assert not collection_disabled({"CLAUDE_HOOK_SPAWNED": "0"}, "/w", tmp_path / ".second-brain")


def test_hook_spawned_session_not_collected(cfg_path, brain, log_dir):
    env = {"CLAUDE_HOOK_SPAWNED": "1"}
    run_hook("user-prompt", json.dumps(prompt_payload()), env, NOW, cfg_path, log_dir)
    run_hook("stop", json.dumps(stop_payload(last_assistant_message="답")), env, NOW, cfg_path, log_dir)
    n = write_note(brain / "base" / "a.md", "n-1")
    run_hook("post-tool-use", json.dumps(read_payload(n)), env, NOW, cfg_path, log_dir)
    assert not (brain / "inbox").exists() and not (brain / "usage").exists()


# --- hc send로 받은 에이전트 사이 메시지는 사용자 글이 아니다 (kind "agent") ---

def _last_entry(brain):
    return read_lines(brain / "inbox" / f"{load_fixture('user_prompt_submit')['session_id']}.jsonl")[-1]


def test_hc_message_recorded_as_agent(cfg_path, brain, log_dir):
    prompt = '<hc from="t10">매니저: 사용자 결정 2-A. token=abcdef123456 로 간다\n```\nls\n```\n</hc>'
    run_hook("user-prompt", json.dumps(prompt_payload(prompt=prompt)), {}, NOW, cfg_path, log_dir)
    e = _last_entry(brain)
    assert e["kind"] == "agent" and e["from"] == "t10"
    assert "abcdef123456" not in e["text"] and "[코드 1줄 생략]" in e["text"]


def test_hc_message_leading_whitespace(cfg_path, brain, log_dir):
    run_hook("user-prompt", json.dumps(prompt_payload(prompt="\n  <hc from='t1'>대기</hc>")), {}, NOW, cfg_path, log_dir)
    e = _last_entry(brain)
    assert e["kind"] == "agent" and e["from"] == "t1"


def test_hc_message_without_from_address(cfg_path, brain, log_dir):
    run_hook("user-prompt", json.dumps(prompt_payload(prompt="<hc from=>x</hc>")), {}, NOW, cfg_path, log_dir)
    e = _last_entry(brain)
    assert e["kind"] == "agent" and "from" not in e


def test_hc_mentioned_later_is_user(cfg_path, brain, log_dir):
    run_hook("user-prompt", json.dumps(prompt_payload(prompt='이거 봐 <hc from="t10">x</hc>')), {}, NOW, cfg_path, log_dir)
    e = _last_entry(brain)
    assert e["kind"] == "user" and "from" not in e


# --- PR #1 리뷰: 멈춘 마운트에서 저장소 확인(is_dir)·쓰기가 막혀도 hook이 기다리지 않는다 ---

@pytest.fixture
def stall_budget(monkeypatch):
    """hook 시간 제한을 짧게 하고, 남은 스레드가 다른 테스트의 reads_pending에 걸리지 않게 _workers를 따로 둔다."""
    import sb.hooks as hooks
    import sb.session_start as ss
    monkeypatch.setattr(ss, "_workers", [])
    monkeypatch.setattr(hooks, "COLLECT_BUDGET", 0.1)
    return ss


def _timeouts(log_dir):
    return [l for l in errors(log_dir) if "TimeoutError" in l]


def test_brain_check_stalled_mount_skips_fast(cfg_path, brain, log_dir, monkeypatch, stall_budget):
    import time
    real_is_dir = Path.is_dir

    def stalled(self):
        if self == brain:
            time.sleep(1.0)
        return real_is_dir(self)
    monkeypatch.setattr(Path, "is_dir", stalled)
    start = time.monotonic()
    assert run_hook("user-prompt", json.dumps(prompt_payload()), {}, NOW, cfg_path, log_dir) == ""
    assert time.monotonic() - start < 0.8
    assert not inbox(brain).exists()
    # 저장소가 없는 것(정상)과 달리 기록을 잃었을 수 있으므로 오류 기록에 남긴다
    assert len(_timeouts(log_dir)) == 1 and "user-prompt" in _timeouts(log_dir)[0]
    assert stall_budget.reads_pending()  # cli는 이걸 보고 os._exit로 바로 끝낸다


def test_stalled_write_skips_fast(cfg_path, brain, log_dir, monkeypatch, stall_budget):
    """저장소 확인은 통과했는데 쓰기(append_entry → mkdir·open·write)가 막혀도 hook은 기다리지 않는다."""
    import time

    import sb.hooks as hooks
    monkeypatch.setattr(hooks, "append_entry", lambda cfg, entry: time.sleep(1.0))
    start = time.monotonic()
    assert run_hook("stop", json.dumps(stop_payload(last_assistant_message="끝")), {}, NOW, cfg_path, log_dir) == ""
    assert time.monotonic() - start < 0.8
    assert len(_timeouts(log_dir)) == 1 and "stop" in _timeouts(log_dir)[0]
    assert stall_budget.reads_pending()


def test_stalled_read_record_skips_fast(cfg_path, brain, log_dir, monkeypatch, stall_budget):
    """record_read(resolve·read_note_id·append_jsonl)도 시간 제한 안에서 한다."""
    import time

    import sb.hooks as hooks
    monkeypatch.setattr(hooks, "record_read", lambda cfg, path, now: time.sleep(1.0))
    start = time.monotonic()
    assert run_hook("post-tool-use", json.dumps(read_payload(str(brain / "base" / "n.md"))), {}, NOW,
                    cfg_path, log_dir) == ""
    assert time.monotonic() - start < 0.8
    assert len(_timeouts(log_dir)) == 1


def test_handler_exception_still_logged(cfg_path, brain, log_dir, monkeypatch, stall_budget):
    """처리기가 스레드에서 돌아도 예외는 전처럼 hook 오류 기록에 남는다."""
    import sb.hooks as hooks

    def boom(cfg, entry):
        raise RuntimeError("쓰기 실패")
    monkeypatch.setattr(hooks, "append_entry", boom)
    assert run_hook("user-prompt", json.dumps(prompt_payload()), {}, NOW, cfg_path, log_dir) == ""
    assert len(errors(log_dir)) == 1 and "user-prompt RuntimeError: 쓰기 실패" in errors(log_dir)[0]
    assert not stall_budget.reads_pending()


def test_brain_check_permission_error_logged(cfg_path, brain, log_dir, monkeypatch, stall_budget):
    """3.9의 is_dir는 EACCES 등을 다시 낸다. hook은 막히지 않고 오류 기록에 남긴다."""
    real_is_dir = Path.is_dir

    def denied(self):
        if self == brain:
            raise PermissionError(13, "Permission denied", str(brain))
        return real_is_dir(self)
    monkeypatch.setattr(Path, "is_dir", denied)
    assert run_hook("user-prompt", json.dumps(prompt_payload()), {}, NOW, cfg_path, log_dir) == ""
    assert not inbox(brain).exists()
    assert len(errors(log_dir)) == 1 and "user-prompt PermissionError" in errors(log_dir)[0]


def test_unrecorded_tool_skips_brain_check(cfg_path, brain, log_dir, monkeypatch, stall_budget):
    """기록하지 않는 도구(Bash 등)의 PostToolUse는 멈춘 마운트를 확인하지 않는다. Read는 전처럼 확인한다."""
    import time
    real_is_dir = Path.is_dir

    def stalled(self):
        if self == brain:
            time.sleep(1.0)
        return real_is_dir(self)
    monkeypatch.setattr(Path, "is_dir", stalled)
    p = {**ask_payload(), "tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": {"stdout": ""}}
    start = time.monotonic()
    assert run_hook("post-tool-use", json.dumps(p), {}, NOW, cfg_path, log_dir) == ""
    assert time.monotonic() - start < 0.05
    assert errors(log_dir) == [] and not stall_budget.reads_pending()
    assert run_hook("post-tool-use", json.dumps(read_payload(str(brain / "base" / "n.md"))), {}, NOW,
                    cfg_path, log_dir) == ""
    assert len(_timeouts(log_dir)) == 1 and "post-tool-use" in _timeouts(log_dir)[0]


# --- Stop에서 중앙 루틴 깨우기 (2-0 Task 11) ---

@pytest.fixture
def kicks(monkeypatch):
    import sb.launchd
    calls = []
    monkeypatch.setattr(sb.launchd, "kick_if_due", lambda cfg, now: calls.append((cfg.device, now)) or True)
    return calls


def test_stop_hook_kicks(cfg_path, brain, log_dir, kicks):
    run_hook("stop", json.dumps(stop_payload(last_assistant_message="답")), {}, NOW, cfg_path, log_dir)
    assert len(read_lines(inbox(brain))) == 1 and kicks == [("macbook-air", NOW)]


def test_stop_hook_disabled_no_kick(cfg_path, brain, log_dir, kicks):
    run_hook("stop", json.dumps(stop_payload(last_assistant_message="답")), {"SB_DISABLE_HOOKS": "1"}, NOW,
             cfg_path, log_dir)
    assert kicks == [] and not inbox(brain).exists()


def test_user_prompt_does_not_kick(cfg_path, brain, log_dir, kicks):
    run_hook("user-prompt", json.dumps(prompt_payload()), {}, NOW, cfg_path, log_dir)
    assert kicks == []


def test_stop_hook_kick_error_logged(cfg_path, brain, log_dir, monkeypatch):
    import sb.launchd

    def broken(cfg, now):
        raise OSError("launchctl 없음")
    monkeypatch.setattr(sb.launchd, "kick_if_due", broken)
    out = run_hook("stop", json.dumps(stop_payload(last_assistant_message="답")), {}, NOW, cfg_path, log_dir)
    assert out == "" and len(read_lines(inbox(brain))) == 1
    errs = errors(log_dir)
    assert len(errs) == 1 and "stop OSError: launchctl 없음" in errs[0]


def test_stop_hook_real_kick_uses_fakes(cfg_path, brain, log_dir, _no_real_launchctl, tmp_path):
    """conftest 대역으로 실제 kick_if_due까지: probe가 쓰이고 kickstart가 한 번 불린다."""
    _, popen = _no_real_launchctl
    run_hook("stop", json.dumps(stop_payload(last_assistant_message="답")), {}, NOW, cfg_path, log_dir)
    assert len(popen.calls) == 1 and popen.calls[0][1] == "kickstart"
    assert (brain / "state" / "probe" / "macbook-air-a.json").exists()
    assert (tmp_path / "sbhome" / "state" / "personal" / "last-kick").exists()


def test_stop_hook_no_kick_without_brain(cfg_path, brain, log_dir, kicks):
    """리뷰 1-10: 이 기기에 저장소가 없으면 깨우지 않는다."""
    brain.rmdir()
    out = run_hook("stop", json.dumps(stop_payload(last_assistant_message="답")), {}, NOW, cfg_path, log_dir)
    assert out == "" and kicks == [] and errors(log_dir) == []


# --- 수집함 항목의 project (2a 결정 2): 그 기기에서 계산해 적는다 ---

@pytest.mark.parametrize("layout,cwd,expected", [
    ("repo", "repo/src", "repo"),                      # git 저장소 안 하위 폴더 → 저장소 이름
    ("worktree", "wt/feature-x", "second-brain"),      # git worktree → 본 저장소 이름 (다른 기기는 계산 못 함)
    ("plain", "plain/notes", "notes"),                 # git 밖 → 폴더 이름
    ("missing", "", None),                             # cwd 없음 → 키 없음
])
def test_entry_has_project(cfg_path, brain, log_dir, tmp_path, layout, cwd, expected):
    work = tmp_path / "w"
    (work / "repo" / ".git").mkdir(parents=True)
    (work / "repo" / "src").mkdir()
    (work / "second-brain" / ".git" / "worktrees" / "feature-x").mkdir(parents=True)
    (work / "wt" / "feature-x").mkdir(parents=True)
    (work / "wt" / "feature-x" / ".git").write_text(
        f"gitdir: {work / 'second-brain' / '.git' / 'worktrees' / 'feature-x'}\n", encoding="utf-8")
    (work / "plain" / "notes").mkdir(parents=True)
    payload = prompt_payload(prompt="안녕", cwd=str(work / cwd) if cwd else "")
    run_hook("user-prompt", json.dumps(payload), {}, NOW, cfg_path, log_dir)
    e = read_lines(inbox(brain))[0]
    assert e.get("project") == expected
    assert ("project" in e) == (expected is not None)


# --- 리뷰 1-6 불변식: cwd 값이 무엇이든 수집 줄은 남고, project 계산 실패는 project만 비운다 ---

@pytest.mark.parametrize("cwd,stored,has_project", [
    (None, "", False), (123, "", False), (["x"], "", False), ({"a": 1}, "", False), (True, "", False),
    ("", "", False), ("/없는/폴더/proj", "/없는/폴더/proj", True), ("a\x00b", "a\x00b", None),
])
@pytest.mark.parametrize("event,payload", [
    ("user-prompt", {"prompt": "안녕"}),
    ("stop", {"last_assistant_message": "답"}),
])
def test_entry_kept_for_any_cwd(cfg_path, brain, log_dir, cwd, stored, has_project, event, payload):
    base = load_fixture("user_prompt_submit") if event == "user-prompt" else load_fixture("stop")
    full = {**base, **payload, "cwd": cwd}
    run_hook(event, json.dumps(full), {}, NOW, cfg_path, log_dir)
    lines = read_lines(inbox(brain, full["session_id"]))
    assert len(lines) == 1 and lines[0]["cwd"] == stored, errors(log_dir)
    if has_project is not None:
        assert ("project" in lines[0]) is has_project


def test_project_failure_only_drops_project(cfg_path, brain, log_dir, monkeypatch):
    import sb.hooks

    def boom(path):
        raise RuntimeError("예상 못 한 실패")
    monkeypatch.setattr(sb.hooks, "project_name", boom)
    run_hook("user-prompt", json.dumps(prompt_payload(prompt="안녕")), {}, NOW, cfg_path, log_dir)
    e = read_lines(inbox(brain))[0]
    assert e["text"] == "안녕" and "project" not in e and errors(log_dir) == []
