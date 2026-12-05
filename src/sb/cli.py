"""sb 명령의 하위 명령 분기."""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from typing import List

from sb.config import DEFAULT_CONFIG_PATH, LOG_DIR

USAGE = "사용법: sb <hook|note|roots|install> ...\n"


def _config_path() -> Path:
    return Path(os.environ["SB_CONFIG"]) if os.environ.get("SB_CONFIG") else DEFAULT_CONFIG_PATH


def _hook(args: List[str]) -> int:
    from sb.hooks import run_hook
    try:
        stdin_text = sys.stdin.read()
    except Exception:
        stdin_text = ""
    out = run_hook(args[0] if args else "", stdin_text, os.environ,
                   datetime.now().astimezone(), _config_path(), LOG_DIR)
    if out:
        sys.stdout.write(out)
    return 0


def _note(args: List[str]) -> int:
    from sb.note import run_note
    code, out, err = run_note(args, os.environ, os.getcwd(), datetime.now().astimezone(), _config_path())
    sys.stdout.write(out)
    sys.stderr.write(err)
    return code


def _roots(args: List[str]) -> int:
    from sb.config import ConfigError, brain_available, load_config, search_roots
    try:
        cfg = load_config(_config_path())
    except ConfigError:
        sys.stderr.write("sb roots: 설정 파일이 없음\n")
        return 1
    if not brain_available(cfg):
        sys.stderr.write(f"sb roots: 저장소가 없음: {cfg.brain_root}\n")
        return 1
    lines = [f"# brain: {cfg.brain_root} ({cfg.purpose})"] + [str(p) for p in search_roots(cfg)]
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def main(argv: List[str]) -> int:
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "hook":
        return _hook(args)
    if cmd == "note":
        return _note(args)
    if cmd == "roots":
        return _roots(args)
    sys.stderr.write(USAGE)
    return 2
