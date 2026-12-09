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
def test_exit_signal_kills_claude_group(tmp_path, sig):
    """끝내는 신호에 python은 예전처럼 바로 끝나고, 새 그룹에서 띄운 claude(여기서는 sh)도 함께 죽는다."""
    import os
    import signal
    import subprocess
    pidfile = tmp_path / "child.pid"
    src = Path(__file__).resolve().parent.parent / "src"
    code = (
        "import os, sys\n"
        f"sys.path.insert(0, {str(src)!r})\n"
        "from sb import llm\n"
        "llm.kill_claude_on_exit_signals()\n"
        f"llm.run_group(['/bin/sh', '-c', 'echo $$ > {pidfile}; sleep 60'], input='', cwd='.',"
        " env=dict(os.environ), timeout=100)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code])
    deadline = time.monotonic() + 10
    while not (pidfile.exists() and pidfile.read_text().strip()) and time.monotonic() < deadline:
        time.sleep(0.05)
    child = int(pidfile.read_text())
    signum = getattr(signal, sig)
    proc.send_signal(signum)
    assert proc.wait(timeout=10) == -signum  # 기본 동작으로 끝남 (finally·예외 없음)
    for _ in range(100):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.kill(child, signal.SIGKILL)
        pytest.fail("끝내는 신호 뒤에도 claude 그룹이 남음")


def test_kill_running_skips_reaped(monkeypatch):
    """거둔 프로세스의 pid는 재사용됐을 수 있으므로 죽이지 않는다."""
    import os
    from types import SimpleNamespace
    killed = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: killed.append(pid))
    monkeypatch.setattr(llm, "_RUNNING", {11: SimpleNamespace(returncode=0), 12: SimpleNamespace(returncode=None)})
    llm.kill_running()
    assert killed == [12]


def test_exit_signal_during_spawn_is_deferred(tmp_path, monkeypatch):
    """claude를 띄우는 중(등록 전)에 온 끝내는 신호는 미뤘다가, 등록한 뒤 그 그룹을 죽이고 끝낸다."""
    import signal
    import subprocess
    killed, died = [], []
    monkeypatch.setattr(llm, "kill_running", lambda: killed.append(sorted(llm._RUNNING)))
    monkeypatch.setattr(llm, "_die", lambda signum: died.append(signum))
    handlers = {}
    monkeypatch.setattr(signal, "signal", lambda s, h: handlers.setdefault(s, h))
    llm.kill_claude_on_exit_signals()
    real_popen = subprocess.Popen

    class SignalledPopen(real_popen):
        def __init__(self, *a, **k):
            handlers[signal.SIGTERM](signal.SIGTERM, None)  # 띄우는 도중에 신호
            super().__init__(*a, **k)
    monkeypatch.setattr(subprocess, "Popen", SignalledPopen)
    monkeypatch.setattr(llm, "_pending_signal", None)
    llm.run_group(["/bin/sh", "-c", "exit 0"], input="", cwd=".", env={}, timeout=5)
    assert died == [signal.SIGTERM]  # 등록한 뒤에 끝냄
    assert killed[0] == [] and len(killed[1]) == 1  # 처리기 때는 몰랐고, 등록한 뒤 그 그룹을 죽임
