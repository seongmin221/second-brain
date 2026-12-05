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


def main(argv: List[str]) -> int:
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "hook":
        return _hook(args)
    if cmd == "note":
        return _note(args)
    sys.stderr.write(USAGE)
    return 2
