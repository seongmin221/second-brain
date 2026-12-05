"""Claude Code hook 처리. 어떤 경우에도 예외를 밖으로 내지 않고, 돌려준 문자열만 stdout이 된다."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Mapping

from sb.config import SB_HOME, Config, ConfigError, brain_available, load_config
from sb.inbox import append_entry, make_entry
from sb.textclean import clean_text

ERROR_LOG_NAME = "hook-errors.log"


def collection_disabled(env: Mapping[str, str], cwd: str, sb_home: Path = SB_HOME) -> bool:
    """루틴·봇의 claude -p 세션은 수집·사용 기록을 끈다 (D25, D33)."""
    if env.get("SB_DISABLE_HOOKS") == "1":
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


def _entry(cfg: Config, payload: dict, kind: str, now: datetime, **fields) -> dict:
    return make_entry(cfg, kind, payload.get("session_id"), payload.get("cwd", ""), now,
                      transcript_path=payload.get("transcript_path"), **fields)


def _user_prompt(cfg: Config, payload: dict, now: datetime) -> None:
    prompt = payload.get("prompt")
    if isinstance(prompt, str) and prompt.strip():
        append_entry(cfg, _entry(cfg, payload, "user", now, text=clean_text(prompt)))


_COLLECTORS = {
    "user-prompt": _user_prompt,
}


def run_hook(event: str, stdin_text: str, env: Mapping[str, str], now: datetime,
             config_path: Path, log_dir: Path) -> str:
    try:
        payload = json.loads(stdin_text)
        if not isinstance(payload, dict):
            raise ValueError("hook 입력이 JSON 객체가 아님")
        handler = _COLLECTORS.get(event)
        if handler is None:
            return ""
        if collection_disabled(env, payload.get("cwd", "")):
            return ""
        try:
            cfg = load_config(config_path)
        except ConfigError:
            return ""
        if not brain_available(cfg):
            return ""
        handler(cfg, payload, now)
        return ""
    except Exception as e:  # hook은 세션을 막지 않는다
        _log_error(Path(log_dir), now, event, e)
        return ""
