"""수집함 세션 파일 읽기와 추출 표시(state/extract/marks.json) (D70, D86, 2a D1).

- 수집함은 다른 기기가 덧붙여 쓰는 중일 수 있다. 줄바꿈으로 끝난 줄만 읽는다. 깨진 줄은 건너뛰되 센다.
- 표시는 세션마다 "추출을 마친 완전한 줄 수"와 첫 줄 지문이다. 같은 세션 id로 새 파일이 생기면(옮긴 뒤 resume)
  지문이 달라 처음부터 읽는다.
- pending은 저장했지만 아직 다 적용하지 않은 판단이다(sb.extract.journal).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from sb.config import Config, valid_session_id
from sb.state import StateError, read_json, state_dir, write_json

COMPLETE_DAYS = 30


@dataclass
class Line:
    n: int  # 0부터
    raw: str  # 줄바꿈 뺀 원문
    entry: Optional[dict]  # None이면 깨진 줄


@dataclass
class Session:
    sid: str
    path: Path
    lines: List[Line]
    head: Optional[str]  # 첫 줄 지문. 줄이 없으면 None
    partial: bool  # 끝에 줄바꿈 없는 조각이 있었음

    def entries(self, start: int = 0, end: Optional[int] = None) -> List[Line]:
        return [l for l in self.lines[start:end] if l.entry is not None]


def fingerprint(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def read_session(path: Path) -> Session:
    path = Path(path)
    text = path.read_bytes().decode("utf-8", errors="replace")
    parts = text.split("\n")
    partial = parts[-1] != ""  # 마지막 조각은 줄바꿈으로 끝나지 않은 것(쓰는 중)이거나 빈 글
    lines: List[Line] = []
    for i, raw in enumerate(parts[:-1]):
        try:
            entry = json.loads(raw)
        except ValueError:
            entry = None
        lines.append(Line(i, raw, entry if isinstance(entry, dict) else None))
    head = fingerprint(lines[0].raw) if lines else None
    return Session(path.stem, path, lines, head, partial)


def list_sessions(brain_root: Path) -> List[Path]:
    """inbox/<sid>.jsonl (숨김·형식이 틀린 이름 제외), 이름순."""
    folder = Path(brain_root) / "inbox"
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []
    return [folder / n for n in sorted(names)
            if n.endswith(".jsonl") and not n.startswith(".") and valid_session_id(n[:-len(".jsonl")])]


_ARCHIVED = re.compile(r"^(?P<sid>[A-Za-z0-9-]+)(?:\.(?P<n>\d+))?\.jsonl$")


def archived_paths(brain_root: Path, sid: str) -> List[Path]:
    """archive/inbox/의 같은 세션 파일: <sid>.jsonl, <sid>.2.jsonl, … (옮긴 순서)."""
    folder = Path(brain_root) / "archive" / "inbox"
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return []
    found = []
    for name in names:
        m = _ARCHIVED.match(name)
        if m and m.group("sid") == sid:
            found.append((int(m.group("n") or 1), folder / name))
    return [p for _, p in sorted(found)]


def archive_target(brain_root: Path, sid: str) -> Path:
    """세션을 옮길 곳. 같은 이름이 있으면 <sid>.<n>.jsonl (세션 id에 '.'이 없어 겹치지 않는다)."""
    folder = Path(brain_root) / "archive" / "inbox"
    n = 1
    while True:
        path = folder / (f"{sid}.jsonl" if n == 1 else f"{sid}.{n}.jsonl")
        if not path.exists():
            return path
        n += 1


def _ts(entry: dict) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(entry.get("ts")))
    except (TypeError, ValueError):
        return None


def is_complete(s: Session, now: datetime) -> bool:
    """세션 완료 (D70): sb-note end가 있거나, 마지막 기록이 COMPLETE_DAYS일보다 오래됨."""
    entries = [l.entry for l in s.lines if l.entry is not None]
    if any(e.get("kind") == "note" and e.get("note_kind") == "end" for e in entries):  # type: ignore[union-attr]
        return True
    last = _ts(entries[-1]) if entries else None  # type: ignore[arg-type]
    if last is None or last.tzinfo is None:
        try:
            last = datetime.fromtimestamp(s.path.stat().st_mtime).astimezone()
        except OSError:
            return False
    return now - last > timedelta(days=COMPLETE_DAYS)


# ---- 표시 ----

@dataclass
class Marks:
    sessions: Dict[str, dict] = field(default_factory=dict)
    pending: Optional[dict] = None
    exclusions_seen: List[str] = field(default_factory=list)  # 관찰로 판단한 제외 항목 키 (Task 10)


def marks_path(cfg: Config) -> Path:
    return state_dir(cfg) / "extract" / "marks.json"


def read_marks(cfg: Config) -> Marks:
    """없으면 빈 표시. 깨졌으면 StateError(추측하지 않는다. 단계가 실패하고 사람이 본다)."""
    data = read_json(marks_path(cfg))
    if data is None:
        return Marks()
    sessions = data.get("sessions", {})
    pending = data.get("pending")
    seen = data.get("exclusions_seen", [])
    if not isinstance(sessions, dict) or not (pending is None or isinstance(pending, dict)) \
            or not isinstance(seen, list):
        raise StateError(f"marks.json 형식이 틀림: {marks_path(cfg)}")
    return Marks(dict(sessions), pending, [str(k) for k in seen])


def write_marks(cfg: Config, marks: Marks) -> None:
    write_json(marks_path(cfg), {"v": 1, "sessions": marks.sessions, "pending": marks.pending,
                                 "exclusions_seen": marks.exclusions_seen})


def start_line(marks: Marks, s: Session) -> int:
    """이 파일에서 추출을 시작할 줄. 표시의 첫 줄 지문이 다르면(다른 파일) 0."""
    m = marks.sessions.get(s.sid)
    if not isinstance(m, dict) or m.get("head") != s.head:
        return 0
    try:
        return max(0, min(int(m.get("line", 0)), len(s.lines)))
    except (TypeError, ValueError):
        return 0
