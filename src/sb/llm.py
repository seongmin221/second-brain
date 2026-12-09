"""루틴과 봇의 `claude -p` 호출 (D25, D33, D64, D69, D79).

판단만 받는다: 읽기 전용 도구(Read·Grep·Glob)와 `--json-schema`로 정한 JSON. 파일은 스크립트가 바꾼다.
작업 폴더는 ~/.second-brain/run, SB_DISABLE_HOOKS=1로 수집 hook을 끈다. 출력 키는
docs/notes/routine-probe.md 1절(structured_output, usage, total_cost_usd, num_turns, is_error)을 따른다.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from sb.config import SB_HOME

RUN_DIR = SB_HOME / "run"
READ_TOOLS = ("Read", "Grep", "Glob")
DENY_TOOLS = ("Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Task")
RESULT_KEY = "structured_output"


class LlmError(Exception):
    pass


@dataclass
class LlmResult:
    data: dict
    usage: dict = field(default_factory=dict)
    cost_usd: Optional[float] = None
    num_turns: int = 0
    duration_ms: int = 0


def claude_bin() -> str:
    env = os.environ.get("SB_CLAUDE_BIN")
    if env:
        return env
    found = shutil.which("claude")
    if found:
        return found
    return str(Path.home() / ".local" / "bin" / "claude")


def build_argv(schema: dict, brain_root: Path, model: str, max_turns: int) -> List[str]:
    return [claude_bin(), "-p", "--model", model, "--output-format", "json",
            "--json-schema", json.dumps(schema, ensure_ascii=False),
            "--allowedTools", ",".join(READ_TOOLS), "--disallowedTools", ",".join(DENY_TOOLS),
            "--add-dir", str(brain_root), "--strict-mcp-config", "--no-session-persistence",
            "--max-turns", str(max_turns)]


KILL_WAIT = 5.0  # 그룹을 죽인 뒤 출력 파이프가 닫히기를 기다리는 시간
_RUNNING: Dict[int, subprocess.Popen] = {}  # 돌고 있는 claude 그룹(pid = pgid)
_spawning = 0  # claude를 띄우는 중인 run_group 수
_pending_signal: Optional[int] = None  # 띄우는 동안 받아 미룬 끝내는 신호


def run_group(argv: List[str], *, input: str, cwd: str, env: dict, timeout: float) -> subprocess.CompletedProcess:
    """subprocess.run과 같지만, 기다림이 어떤 까닭으로든 끝나면(시간 초과, 예외) 프로세스 그룹 전체를 죽인다.
    시간 초과는 subprocess.TimeoutExpired. claude는 새 세션(그룹)에서 띄우므로 부른 프로세스만 끝나면 claude가 남는다.
    돌고 있는 동안은 _RUNNING에 올려, 끝내는 신호를 받으면 함께 죽인다(kill_claude_on_exit_signals).
    claude가 띄운 자식이 출력 파이프를 붙잡고 있어도 오래 기다리지 않는다."""
    global _spawning
    _spawning += 1  # 띄우는 동안 온 끝내는 신호는 등록한 뒤로 미룬다 (등록 전이면 죽일 그룹을 모른다)
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, cwd=cwd, env=env, start_new_session=True)
        _RUNNING[proc.pid] = proc
    finally:
        _spawning -= 1
        if _pending_signal is not None:
            kill_running()
            _die(_pending_signal)
    try:
        out, err = proc.communicate(input, timeout=timeout)
    except BaseException:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:  # 그룹을 떠난 자손이 파이프를 붙잡고 있어도 오래 기다리지 않는다
            proc.communicate(timeout=KILL_WAIT)
        except subprocess.TimeoutExpired:
            for f in (proc.stdin, proc.stdout, proc.stderr):
                if f is not None:
                    f.close()
            proc.wait()
        raise
    finally:
        _RUNNING.pop(proc.pid, None)
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def kill_running() -> None:
    """돌고 있는 claude 그룹을 모두 죽인다. 이미 거둔(returncode가 있는) 것은 pid가 재사용됐을 수 있어 건너뛴다."""
    for pid, proc in list(_RUNNING.items()):
        if proc.returncode is None:
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass


EXIT_SIGNALS = (signal.SIGTERM, signal.SIGHUP)


def kill_claude_on_exit_signals() -> None:
    """launchd가 job을 내리거나 지울 때 보내는 SIGTERM(sb-launcher가 넘기는 HUP도)에 claude 그룹을 함께 죽인다.
    claude는 새 세션에서 띄우므로, 기본 동작대로 python만 죽으면 claude가 남는다(D91 진단에서 doctor가 남김).
    그룹을 죽인 뒤에는 기본 동작으로 바로 끝난다. 예외를 던지지 않으므로 lock 잡기·풀기 도중에 끊기는 일이
    더 생기지 않는다. 쥐고 있던 클라우드 lock은 죽은 실행처럼 TTL 뒤 다음 실행이 넘겨받는다.
    SIGINT(Ctrl-C)는 손대지 않는다: KeyboardInterrupt가 run_group의 except에서 그룹을 죽인다.
    launchd가 띄우는 명령(routine run, doctor --ping-only, bot)에서만 main 스레드에서 부른다. 손으로 실행한
    doctor --launchd는 finally에서 제출한 job을 지워야 하므로 걸지 않는다."""
    def handler(signum: int, frame: object) -> None:
        global _pending_signal
        kill_running()
        if _spawning:  # claude를 띄우는 중: run_group이 등록한 뒤 죽이고 끝낸다
            _pending_signal = signum
            return
        _die(signum)
    for s in EXIT_SIGNALS:
        signal.signal(s, handler)


def _die(signum: int) -> None:
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)


def _parse(stdout: str) -> dict:
    text = (stdout or "").strip()
    try:
        data = json.loads(text)
    except ValueError:
        lines = [l for l in text.splitlines() if l.strip()]
        try:
            data = json.loads(lines[-1]) if lines else None
        except ValueError:
            data = None
    if not isinstance(data, dict):
        raise LlmError(f"claude 출력이 JSON 객체가 아님: {text[:200]!r}")
    return data


DEFAULT_MODEL = "sonnet"
DEFAULT_MAX_TURNS = 30
DEFAULT_TIMEOUT = 900.0


def run_json(prompt: str, schema: dict, *, brain_root: Path, model: str = DEFAULT_MODEL,
             max_turns: int = DEFAULT_MAX_TURNS, timeout: float = DEFAULT_TIMEOUT, run: Callable = run_group,
             log: Optional[Callable[[str], None]] = None) -> LlmResult:
    argv = build_argv(schema, brain_root, model, max_turns)
    RUN_DIR.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "SB_DISABLE_HOOKS": "1"}

    def fail(msg: str) -> LlmError:
        if log is not None:
            log(f"llm 실패: {msg}")
        return LlmError(msg)

    try:
        proc = run(argv, input=prompt, cwd=str(RUN_DIR), env=env, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise fail(f"claude -p가 {timeout:g}초 안에 끝나지 않음") from e
    except OSError as e:
        raise fail(f"claude를 실행하지 못함 ({claude_bin()}): {e}") from e
    if proc.returncode != 0:
        tail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
        raise fail(f"claude -p 종료 코드 {proc.returncode}: {tail}")
    try:
        out = _parse(proc.stdout)
    except LlmError as e:
        raise fail(str(e)) from e
    usage = out.get("usage") if isinstance(out.get("usage"), dict) else {}
    result = LlmResult(out.get(RESULT_KEY) if isinstance(out.get(RESULT_KEY), dict) else {},
                       usage, out.get("total_cost_usd"), int(out.get("num_turns") or 0),
                       int(out.get("duration_ms") or 0))
    if log is not None:
        log(f"llm turns={result.num_turns} in={usage.get('input_tokens')} out={usage.get('output_tokens')}"
            f" cache_read={usage.get('cache_read_input_tokens')} cost={result.cost_usd}")
    if out.get("is_error"):
        raise fail(f"claude -p 오류 ({out.get('subtype')}): {str(out.get('result'))[:200]}")
    if not isinstance(out.get(RESULT_KEY), dict):
        raise fail(f"구조화 결과({RESULT_KEY})가 없음 (subtype {out.get('subtype')})")
    return result


# Read 1번 + 구조화 결과 1번 + 끝맺음으로 3 turn을 쓴다(실측). 3이면 한도에 딱 맞아 흔들리므로 여유를 둔다.
PING_MAX_TURNS = 5
PING_SCHEMA = {"type": "object", "properties": {"first_line": {"type": "string"}}, "required": ["first_line"]}


def ping(brain_root: Path, timeout: float = 120, run: Callable = run_group,
         log: Optional[Callable[[str], None]] = None) -> LlmResult:
    """claude가 인증되고 brain 파일을 Read로 읽는지 본다 (D32 대신, 루틴 사전 점검과 doctor)."""
    path = Path(brain_root) / "important" / "index.md"
    result = run_json(f"{path} 첫 줄을 Read로 읽어 first_line에 넣어라.", PING_SCHEMA, brain_root=brain_root,
                      max_turns=PING_MAX_TURNS, timeout=timeout, run=run, log=log)
    first = result.data.get("first_line")
    if not isinstance(first, str) or not first.strip():
        raise LlmError(f"ping: brain 파일의 첫 줄을 받지 못함 ({first!r})")
    return result
