"""노트 read 사용 기록: usage/<purpose>-<device>.jsonl에 id·시각·종류만 남긴다 (D11, D43, D61)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

from sb.config import Config, brain_available, usage_file
from sb.fsio import append_jsonl

EXCLUDED_TOP = ("inbox", "usage", "state", "archive", "reports")


def read_note_id(path: Path, max_bytes: int = 8192) -> Optional[str]:
    try:
        with open(path, "rb") as f:
            head = f.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return None
    lines = head.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    try:
        end = next(i for i, l in enumerate(lines[1:], 1) if l.strip() == "---")
    except StopIteration:
        return None
    for line in lines[1:end]:
        if line.startswith("id:"):
            value = line[3:].strip().strip("\"'")
            return value or None
    return None


def record_read(cfg: Config, path: Path, now: datetime) -> bool:
    if not brain_available(cfg):
        return False
    try:
        rel = Path(path).resolve().relative_to(cfg.brain_root.resolve())
    except (ValueError, OSError):
        return False
    if not rel.parts or rel.parts[0] in EXCLUDED_TOP or any(p.startswith(".") for p in rel.parts):
        return False
    if rel.suffix != ".md":
        return False
    note_id = read_note_id(path)
    if note_id is None:
        return False
    append_jsonl(usage_file(cfg), {"ts": now.isoformat(timespec="seconds"), "id": note_id, "event": "read"})
    return True
