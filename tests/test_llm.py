from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

import sb.llm as llm
from sb.llm import LlmError, build_argv, ping, run_json

FAKE = Path(__file__).parent / "fake_claude.py"
OK = {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"x": 1},
      "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 7}, "num_turns": 2,
      "duration_ms": 30, "total_cost_usd": 0.01}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    wrapper = tmp_path / "claude"
    wrapper.write_text(f"#!/bin/sh\nexec '{sys.executable}' '{FAKE}' \"$@\"\n")
    wrapper.chmod(0o755)
    monkeypatch.setenv("SB_CLAUDE_BIN", str(wrapper))
    monkeypatch.setattr(llm, "RUN_DIR", tmp_path / "sbh" / "run")
    log = tmp_path / "fake-log.json"
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    out = tmp_path / "out.json"
    monkeypatch.setenv("FAKE_CLAUDE_OUT", str(out))
    monkeypatch.delenv("SB_DISABLE_HOOKS", raising=False)

    def respond(obj):
        out.write_text(obj if isinstance(obj, str) else json.dumps(obj))
    respond(OK)
    return respond, log


def test_run_json_ok(tmp_path, fake):
    _, fake_log = fake
    lines = []
    r = run_json("p", {"type": "object"}, brain_root=tmp_path, log=lines.append)
    assert r.data == {"x": 1} and r.num_turns == 2 and r.cost_usd == 0.01 and r.duration_ms == 30
    assert "turns=2" in lines[0] and "in=10" in lines[0] and "out=5" in lines[0] and "cache_read=7" in lines[0]
    called = json.loads(fake_log.read_text())
    assert called["stdin"] == "p" and called["env_sb_disable"] == "1" and called["cwd"].endswith("/run")
    argv = called["argv"]
    assert "--json-schema" in argv and "Write" in argv[argv.index("--disallowedTools") + 1]
    assert argv[argv.index("--allowedTools") + 1] == "Read,Grep,Glob"


def test_nonzero_exit(tmp_path, fake, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_EXIT", "1")
    with pytest.raises(LlmError):
        run_json("p", {}, brain_root=tmp_path)


def test_is_error(tmp_path, fake):
    respond, _ = fake
    respond({**OK, "is_error": True, "subtype": "error_max_turns"})
    lines = []
    with pytest.raises(LlmError):
        run_json("p", {}, brain_root=tmp_path, log=lines.append)
    assert any("turns=" in l for l in lines) and any("llm 실패" in l for l in lines)


def test_missing_structured(tmp_path, fake):
    respond, _ = fake
    respond({k: v for k, v in OK.items() if k != "structured_output"})
    with pytest.raises(LlmError):
        run_json("p", {}, brain_root=tmp_path)


def test_not_json(tmp_path, fake):
    respond, _ = fake
    respond("로그인이 필요합니다")
    with pytest.raises(LlmError):
        run_json("p", {}, brain_root=tmp_path)


def test_timeout(tmp_path, fake, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP", "5")
    start = time.monotonic()
    with pytest.raises(LlmError):
        run_json("p", {}, brain_root=tmp_path, timeout=0.5)
    assert time.monotonic() - start < 3


def test_build_argv_has_add_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SB_CLAUDE_BIN", "/x/claude")
    argv = build_argv({"type": "object", "title": "한글"}, tmp_path, "sonnet", 30)
    assert argv[:2] == ["/x/claude", "-p"]
    assert argv[argv.index("--add-dir") + 1] == str(tmp_path)
    assert argv[argv.index("--model") + 1] == "sonnet" and argv[argv.index("--max-turns") + 1] == "30"
    assert "한글" in argv[argv.index("--json-schema") + 1]
    for flag in ("--strict-mcp-config", "--no-session-persistence", "--output-format"):
        assert flag in argv


def test_ping(tmp_path, fake):
    respond, fake_log = fake
    respond({**OK, "structured_output": {"first_line": "# 장기기억"}})
    assert ping(tmp_path).data["first_line"] == "# 장기기억"
    called = json.loads(fake_log.read_text())
    assert str(tmp_path / "important" / "index.md") in called["stdin"]
    assert called["argv"][called["argv"].index("--max-turns") + 1] == "5"
    respond({**OK, "structured_output": {"first_line": ""}})
    with pytest.raises(LlmError):
        ping(tmp_path)


# ---- D91 진단에서 찾음: launchd가 job을 지우면(SIGTERM) claude가 남았다 ----

@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"])
def test_sigterm_kills_claude_group(tmp_path, sig):
    """sb routine·bot은 SIGTERM을 SystemExit으로 바꾸고, run_group은 기다림이 어떻게 끝나든 claude 그룹을 죽인다.
    전에는 python만 죽고 새 그룹의 claude(여기서는 sh)가 남았다."""
    import os
    import signal
    import subprocess
    pidfile = tmp_path / "child.pid"
    src = Path(__file__).resolve().parent.parent / "src"
    code = (
        "import os, sys\n"
        f"sys.path.insert(0, {str(src)!r})\n"
        "from sb import cli, llm\n"
        "cli._exit_on_sigterm()\n"
        f"llm.run_group(['/bin/sh', '-c', 'echo $$ > {pidfile}; sleep 60'], input='', cwd='.',"
        " env=dict(os.environ), timeout=100)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code])
    deadline = time.monotonic() + 10
    while not (pidfile.exists() and pidfile.read_text().strip()) and time.monotonic() < deadline:
        time.sleep(0.05)
    child = int(pidfile.read_text())
    signum = getattr(signal, sig)  # sb-launcher는 TERM·HUP을 넘긴다
    proc.send_signal(signum)
    assert proc.wait(timeout=10) == 128 + signum
    for _ in range(100):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.kill(child, signal.SIGKILL)
        pytest.fail("python이 끝난 뒤에도 claude 그룹이 남음")
