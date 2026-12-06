"""수집함(inbox/<session_id>.jsonl) 항목 만들기와 쓰기 (D68, D70)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

from sb.config import Config, brain_available, inbox_file
from sb.fsio import append_jsonl

ENTRY_VERSION = 1


def make_entry(cfg: Config, kind: str, session_id: str, cwd: str, now: datetime,
               transcript_path: Optional[str] = None, **fields) -> dict:
    entry = {
        "v": ENTRY_VERSION,
        "ts": now.isoformat(timespec="seconds"),
        "session_id": session_id,
        "device": cfg.device,
        "cwd": cwd,
        "kind": kind,
    }
    if transcript_path:
        entry["transcript_path"] = transcript_path
    entry.update(fields)
    return entry


def append_entry(cfg: Config, entry: dict) -> Optional[Path]:
    """저장소가 없으면 쓰지 않고 None. 다른 곳에 대신 쓰지 않는다 (D35, D61)."""
    if not brain_available(cfg):
        return None
    path = inbox_file(cfg, entry["session_id"])
    append_jsonl(path, entry)
    return path
