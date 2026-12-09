"""Claude Code hook 처리. 어떤 경우에도 예외를 밖으로 내지 않고, 돌려준 문자열만 stdout이 된다."""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Mapping, Optional

from sb.config import SB_HOME, Config, ConfigError, brain_available, load_config
from sb.inbox import append_entry, make_entry
from sb.project import project_name
from sb.textclean import clean_obj, clean_text
from sb.usage import record_read
from sb.session_start import SB_GUIDE, build_context, call_within

ERROR_LOG_NAME = "hook-errors.log"
# 멈춘 마운트에서 저장소 확인과 기록(쓰기·사용 기록)을 함께 기다리는 시간. hook timeout(10초)보다 짧게.
# 평소에는 수 ms면 끝나므로, 넘으면 매 턴을 붙잡지 않고 건너뛴다.
COLLECT_BUDGET = 5.0


def collection_disabled(env: Mapping[str, str], cwd: str, sb_home: Path = SB_HOME) -> bool:
    """루틴·봇의 claude -p 세션은 수집·사용 기록을 끈다 (D25, D33)."""
    if env.get("SB_DISABLE_HOOKS") == "1":
        return True
    if env.get("CLAUDE_HOOK_SPAWNED") == "1":  # 다른 hook이 떼어 낸 claude -p (예: log-conversation)
        return True
    if not cwd:
        return False
    try:
        Path(cwd).resolve().relative_to(Path(sb_home).resolve())
        return True
    except ValueError:
        return False


def _log_error(log_dir: Path, now: datetime, event: str, exc: BaseException) -> None:
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        msg = str(exc).replace("\n", " ")
        with open(log_dir / ERROR_LOG_NAME, "a", encoding="utf-8") as f:
            f.write(f"{now.isoformat(timespec='seconds')} {event} {type(exc).__name__}: {msg}\n")
    except Exception:
        pass


def _cwd(payload: dict) -> str:
    """hook 입력의 작업 폴더. 글이 아니면(없음·null·숫자 등) 없는 것으로 본다. hook 입력 값의 타입을 믿지 않고
    cwd를 쓰는 곳(끄기 판정·수집 항목·project·SessionStart)은 모두 이것을 거친다 (2a 리뷰 1-6)."""
    cwd = payload.get("cwd")
    return cwd if isinstance(cwd, str) else ""


def _project(cwd: str) -> Optional[str]:
    """그 기기에서 계산한 프로젝트 이름. 추출하는 다른 기기는 이 작업 폴더를 볼 수 없어 같은 이름을 계산할 수 없다
    (2a 결정 2). 작업 일지 경로(SessionStart)와 같은 함수다. project는 덧붙이는 값이라, 계산이 어떤 이유로
    실패해도 project만 비우고 수집 줄은 남긴다 (2a 리뷰 1-6)."""
    if not cwd:
        return None
    try:
        return project_name(Path(cwd))
    except Exception:
        return None


def _entry(cfg: Config, payload: dict, kind: str, now: datetime, **fields) -> dict:
    cwd = _cwd(payload)
    project = _project(cwd)
    if project is not None:
        fields["project"] = project
    return make_entry(cfg, kind, payload.get("session_id"), cwd, now,
                      transcript_path=payload.get("transcript_path"), **fields)


# hc send로 받은 에이전트 사이 메시지 (예: <hc from="t10">…</hc>). 사용자 글이 아니므로 kind "agent".
_HC_RE = re.compile(r"""\A\s*<hc\s+from=(?:"([^"]*)"|'([^']*)'|([^\s>]*))""")


def _user_prompt(cfg: Config, payload: dict, now: datetime) -> None:
    prompt = payload.get("prompt")
    if not (isinstance(prompt, str) and prompt.strip()):
        return
    m = _HC_RE.match(prompt)
    if m is None:
        append_entry(cfg, _entry(cfg, payload, "user", now, text=clean_text(prompt)))
        return
    sender = next((g for g in m.groups() if g), None)
    extra = {"from": sender} if sender else {}
    append_entry(cfg, _entry(cfg, payload, "agent", now, text=clean_text(prompt), **extra))


def _stop(cfg: Config, payload: dict, now: datetime) -> None:
    """그 턴의 마지막 응답 글 (Task 1 판정 A: last_assistant_message만 쓴다)."""
    msg = payload.get("last_assistant_message")
    if isinstance(msg, str) and msg.strip():
        append_entry(cfg, _entry(cfg, payload, "assistant", now, text=clean_text(msg), source="hook"))


def _dict_at(obj: object, key: str) -> dict:
    value = obj.get(key) if isinstance(obj, dict) else None
    return value if isinstance(value, dict) else {}


def _str(value: object) -> str:
    """도구 입력의 글 필드가 문자열이 아니어도 질문 기록 전체를 잃지 않게 한다."""
    return value if isinstance(value, str) else ""


def _ask_user_question(cfg: Config, payload: dict, now: datetime) -> None:
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    response = payload.get("tool_response")
    answers = _dict_at(response, "answers") or _dict_at(tool_input, "answers")
    annotations = _dict_at(response, "annotations") or _dict_at(tool_input, "annotations")
    items = []
    found = False
    for q in tool_input.get("questions") or []:
        if not isinstance(q, dict):
            continue
        text = _str(q.get("question"))
        answer = answers.get(text)
        found = found or isinstance(answer, str)
        item = {
            "question": clean_text(text),
            "header": clean_text(_str(q.get("header"))),
            "options": [clean_text(_str(o.get("label"))) for o in q.get("options") or [] if isinstance(o, dict)],
            "multi": bool(q.get("multiSelect")),
            "answer": clean_text(answer) if isinstance(answer, str) else None,
        }
        note = annotations.get(text)
        notes = note.get("notes") if isinstance(note, dict) else note
        if isinstance(notes, str) and notes.strip():
            item["notes"] = clean_text(notes)
        items.append(item)
    fields = {"items": items}
    if not found:
        fields["raw_response"] = clean_obj(response)
    append_entry(cfg, _entry(cfg, payload, "qa", now, **fields))


def _read(cfg: Config, payload: dict, now: datetime) -> None:
    tool_input = payload.get("tool_input")
    file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if isinstance(file_path, str) and file_path:
        record_read(cfg, Path(file_path), now)


_TOOL_COLLECTORS = {
    "AskUserQuestion": _ask_user_question,
    "Read": _read,
}


def _post_tool_use(cfg: Config, payload: dict, now: datetime) -> None:
    handler = _TOOL_COLLECTORS.get(payload.get("tool_name"))
    if handler is not None:
        handler(cfg, payload, now)


_COLLECTORS = {
    "user-prompt": _user_prompt,
    "stop": _stop,
    "post-tool-use": _post_tool_use,
}


def _session_start_output(context: str, warnings: list) -> str:
    out: dict = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": context}}
    if warnings:
        out["systemMessage"] = "\n".join(warnings)
    return json.dumps(out, ensure_ascii=False)


def _session_start(stdin_text: str, env: Mapping[str, str], now: datetime,
                   config_path: Path, log_dir: Path) -> str:
    """안내는 어떤 경우에도 나간다 (D24, D72)."""
    try:
        payload = json.loads(stdin_text)
        if not isinstance(payload, dict):
            raise ValueError("hook 입력이 JSON 객체가 아님")
        cwd = _cwd(payload)
        cfg_error = None
        try:
            cfg = load_config(config_path)
        except ConfigError as e:
            cfg, cfg_error = None, e
        context, warnings = build_context(cfg, Path(cwd) if cwd else None, collection_disabled(env, cwd),
                                          on_error=lambda e: _log_error(Path(log_dir), now, "session-start", e))
        if cfg_error is not None and Path(config_path).exists():  # 파일은 있는데 깨졌으면 "없음"이 아니라 그 이유를 알린다
            warnings = [f"Second Brain: {cfg_error}"]
        return _session_start_output(context, warnings)
    except Exception as e:
        _log_error(Path(log_dir), now, "session-start", e)
        return _session_start_output(SB_GUIDE, [])


def _pre_tool_use(stdin_text: str, config_path: Path) -> None:
    """D85: Read 도구가 brain 파일을 열기 전에 내려받아 둔다. 기록이 아니므로 수집이 꺼져 있어도 한다."""
    payload = json.loads(stdin_text)
    if not isinstance(payload, dict):
        raise ValueError("hook 입력이 JSON 객체가 아님")
    if payload.get("tool_name") != "Read":
        return
    tool_input = payload.get("tool_input")
    file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not (isinstance(file_path, str) and file_path):
        return
    try:
        cfg = load_config(config_path)
    except ConfigError:
        return
    from sb import fetch
    fetch.fetch_file(Path(file_path), fetch.FETCH_BUDGET, root=cfg.brain_root)  # brain 밖이면 아무것도 하지 않는다


def run_hook(event: str, stdin_text: str, env: Mapping[str, str], now: datetime,
             config_path: Path, log_dir: Path) -> str:
    if event == "session-start":
        return _session_start(stdin_text, env, now, config_path, log_dir)
    if event == "pre-tool-use":
        try:
            _pre_tool_use(stdin_text, config_path)
        except Exception as e:  # hook은 세션을 막지 않는다
            _log_error(Path(log_dir), now, event, e)
        return ""
    try:
        payload = json.loads(stdin_text)
        if not isinstance(payload, dict):
            raise ValueError("hook 입력이 JSON 객체가 아님")
        handler = _COLLECTORS.get(event)
        if handler is None:
            return ""
        if event == "post-tool-use" and payload.get("tool_name") not in _TOOL_COLLECTORS:
            return ""  # 기록하지 않는 도구는 저장소를 확인하지 않는다 (멈춘 마운트에서 도구마다 기다리지 않게)
        if collection_disabled(env, _cwd(payload)):
            return ""
        try:
            cfg = load_config(config_path)
        except ConfigError:
            return ""
        def collect() -> bool:
            if not brain_available(cfg):  # 저장소가 없으면(이 기기에 없음) 조용히 건너뛴다 (D35, D61)
                return False
            handler(cfg, payload, now)
            return True

        # 멈춘 마운트에서는 is_dir도, 그 뒤의 mkdir·open·write·resolve도 막힌다. 확인과 기록을 한 스레드에서
        # 하고 COLLECT_BUDGET만 기다린다. 처리기가 낸 예외는 call_within이 다시 내므로 아래에서 기록된다.
        finished, available = call_within(collect, COLLECT_BUDGET, name="sb-collect")
        if not finished:  # 저장소 없음과 달리 기록을 잃었을 수 있으므로 오류 기록에 남긴다
            raise TimeoutError(f"저장소 확인·기록을 {COLLECT_BUDGET:g}초 안에 끝내지 못함"
                               f" (클라우드 드라이브가 멈췄을 수 있음): {cfg.brain_root}")
        if event == "stop" and available:  # 루틴 깨우기 (D86). 5분에 한 번, 오늘 끝났으면 하지 않는다. 저장소 없으면 안 함
            from sb import launchd
            launchd.kick_if_due(cfg, now)
        return ""
    except Exception as e:  # hook은 세션을 막지 않는다
        _log_error(Path(log_dir), now, event, e)
        return ""
