"""2a 추출 테스트 공용 도구."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from sb.config import Config

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 9, 21, 0, tzinfo=KST)
TODAY = NOW.date().isoformat()
RUN = "20261209T210000-mac-mini-seongmin"


def make_cfg(tmp_path: Path) -> Config:
    brain = tmp_path / "brain"
    for d in ("base", "important", "projects", "archive", "inbox", "state"):
        (brain / d).mkdir(parents=True, exist_ok=True)
    (brain / "base" / "index.md").write_text("# 단기기억\n", encoding="utf-8")
    return Config("personal", "mac-mini-seongmin", brain, None)


def entry(kind: str, text: str = "", *, sid: str = "s1", ts: Optional[str] = None, minute: int = 0,
          project: Optional[str] = "second-brain", cwd: str = "/Users/u/second-brain", **fields) -> dict:
    e = {"v": 1, "ts": ts or (NOW - timedelta(hours=1) + timedelta(minutes=minute)).isoformat(timespec="seconds"),
         "session_id": sid, "device": "mac-mini-seongmin", "cwd": cwd, "kind": kind}
    if project is not None:
        e["project"] = project
    if text:
        e["text"] = text
    e.update(fields)
    return e


def write_inbox(cfg: Config, sid: str, entries: List[dict], *, tail: str = "") -> Path:
    path = cfg.brain_root / "inbox" / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
        f.write(tail)
    return path
