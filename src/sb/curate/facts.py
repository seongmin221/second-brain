"""정리 단계가 같이 쓰는 집계: 사용 기록, 실제 세션, 관찰 점수, 노트 활동 시각, 계층 이동 시각, 제외 색인.

모두 파일에서 다시 계산하고 저장하지 않는다(끊긴 뒤 다시 돌아도 같은 값).
- usage: 모든 usage/*.jsonl(다른 기기 파일·충돌 사본 포함)을 합친 뒤 (ts, id, event)가 같은 줄은 한 번으로 센다.
  2a는 끊긴 뒤 다시 적용하면 같은 이벤트 줄을 다시 덧붙인다 (2a가 2c에 넘기는 계약).
- 세션: 관찰·교정의 sessions는 LLM이 밝힌 근거 세션 id다. 실제로 있는 세션(inbox/·archive/inbox/ 파일)만 센다.
  LLM이 지어낸 id는 거른다 (2a 리뷰 2 important). sessions가 없으면 서로 다른 세션으로 세지 않는다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, tzinfo
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from sb.config import Config
from sb.frontmatter import FrontmatterError, parse
from sb.notes import Note, NoteStore, OpError

EVENT_POINTS = {"applied": 1, "marked": 3}  # D43: read는 0점(미사용 판정에만)
_JOURNAL_DAY = re.compile(r"^### (\d{4}-\d{2}-\d{2})\s*$", re.M)


# ---- 시각 ----

def to_date(value: object) -> Optional[date]:
    """'YYYY-MM-DD' 또는 ISO 시각 글을 날짜로. 읽지 못하면 None."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value).date() if "T" in value else date.fromisoformat(value[:10])
    except ValueError:
        return None


def to_datetime(value: object, tz: Optional[tzinfo]) -> Optional[datetime]:
    """ISO 시각 글을 시간대 있는 시각으로. 날짜만이면 그날 0시, 시간대가 없으면 tz로 본다."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value) if "T" in value or " " in value else \
            datetime.combine(date.fromisoformat(value[:10]), time())
    except ValueError:
        return None
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt


# ---- 노트 ----

def folder(store: NoteStore, note: Note) -> str:
    """노트의 맨 위 폴더(base·important·projects·archive). 계층은 폴더로 본다 (D72)."""
    return store.rel(note.path).split("/", 1)[0]


# ---- 노트 읽기: curate가 노트를 읽는 길은 여기 둘뿐이다 (리뷰 1 묶음 X) ----
# 판정은 NoteStore._load와 같다: 없거나·정본을 정할 수 없거나(중복)·읽지 못한(파일 읽기·디코딩·frontmatter) 노트는
# 그 노트 하나의 문제(OpError)다. 부르는 쪽은 OpError만 잡아 그 항목의 오류로 남기고 계속한다.
# 단계 전체를 멈추는 것은 쓰기 OSError(ApplyAborted 계약)뿐이다.
_READ_ERRORS = (FrontmatterError, OSError, UnicodeDecodeError)


def _unreadable(store: NoteStore, note_id: str, e: Exception) -> OpError:
    path = store.ids.get(note_id)
    where = f"{note_id}, {store.rel(path)}" if path is not None else note_id
    return OpError(f"노트를 읽지 못함 ({where}): {type(e).__name__}: {e}")


def read_note(store: NoteStore, note_id: str) -> Note:
    """노트 하나. 없거나 중복이거나 읽지 못하면 OpError."""
    if note_id not in store.ids and note_id not in store.duplicates:
        raise OpError(f"없는 노트 id: {note_id}")
    try:
        return store.get(note_id)  # 중복이면 OpError
    except _READ_ERRORS as e:
        raise _unreadable(store, note_id, e) from e


def note_text(store: NoteStore, note_id: str) -> str:
    """노트 파일의 글 그대로(고치기 전 해시용, NoteStore가 사본에 남기는 글과 같은 읽기). 판정은 read_note와 같다."""
    if note_id in store.duplicates or note_id not in store.ids:
        raise OpError(f"없거나 정본을 정할 수 없는 노트 id: {note_id}")
    try:
        return store.ids[note_id].read_text(encoding="utf-8")
    except _READ_ERRORS as e:
        raise _unreadable(store, note_id, e) from e


def load_notes(store: NoteStore, log: Optional[Callable[[str], None]] = None) -> Dict[str, Note]:
    """정본 노트 전부(보관된 것 포함). 읽지 못한 노트는 건너뛰고 로그에 남긴다."""
    out: Dict[str, Note] = {}
    for note_id in sorted(store.ids):
        try:
            out[note_id] = read_note(store, note_id)
        except OpError as e:
            if log is not None:
                log(f"정리: 노트를 건너뜀: {e}")
    return out


def protected(note: Note) -> Optional[str]:
    """자동 정리(보관·강등·내릴 후보·합쳐 없애기)가 건드리면 안 되는 노트면 그 이유 (리뷰 1 #5).
    사용자가 버튼으로 고른 효과는 사용자 결정이라 이 판정을 거치지 않지만, 보호된 노트를 질문 후보로 묻지는 않는다."""
    if note.meta.get("pinned") is True:
        return "고정(pinned)"
    return None


def note_type(note: Note) -> str:
    return str(note.meta.get("type") or "")


def id_list(value: object) -> List[str]:
    """frontmatter의 id 목록(evidence·sessions 등). 글이 아닌 항목은 뺀다."""
    if isinstance(value, str):
        return [value] if value else []
    return [str(x) for x in value if isinstance(x, (str, int)) and not isinstance(x, bool) and str(x)] \
        if isinstance(value, list) else []


def journal_last_date(body: str) -> Optional[date]:
    """작업 일지 본문의 `### YYYY-MM-DD` 중 가장 늦은 날 (D73 "새 일지")."""
    days = [to_date(m) for m in _JOURNAL_DAY.findall(body or "")]
    days = [d for d in days if d is not None]
    return max(days) if days else None


# ---- 사용 기록 ----

@dataclass
class Usage:
    last: Dict[str, datetime] = field(default_factory=dict)  # read·applied·marked 중 가장 최근
    events: Dict[str, List[Tuple[datetime, str]]] = field(default_factory=dict)  # applied·marked

    def score(self, note_id: str, since: datetime) -> int:
        return sum(EVENT_POINTS[e] for ts, e in self.events.get(note_id, []) if ts >= since)

    def marked_since(self, note_id: str, since: datetime) -> bool:
        return any(e == "marked" and ts >= since for ts, e in self.events.get(note_id, []))


def _complete_lines(path: Path) -> Iterable[str]:
    text = path.read_bytes().decode("utf-8", errors="replace")
    lines = text.split("\n")
    return lines[:-1]  # 마지막 조각은 줄바꿈으로 끝나지 않았다(쓰는 중이거나 빈 글)


def read_usage(brain_root: Path, tz: Optional[tzinfo]) -> Usage:
    keys: Set[Tuple[str, str, str]] = set()
    folder_ = Path(brain_root) / "usage"
    for path in sorted(folder_.glob("*.jsonl")) if folder_.is_dir() else []:
        if path.name.startswith("."):
            continue
        for line in _complete_lines(path):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            ts, note_id, event = row.get("ts"), row.get("id"), row.get("event")
            if isinstance(ts, str) and isinstance(note_id, str) and note_id and event in ("read", "applied", "marked"):
                keys.add((ts, note_id, str(event)))
    usage = Usage()
    for ts_text, note_id, event in sorted(keys):
        ts = to_datetime(ts_text, tz)
        if ts is None:
            continue
        if note_id not in usage.last or ts > usage.last[note_id]:
            usage.last[note_id] = ts
        if event in EVENT_POINTS:
            usage.events.setdefault(note_id, []).append((ts, event))
    return usage


# ---- 세션 ----

def real_sessions(brain_root: Path) -> Set[str]:
    """inbox/<sid>.jsonl과 archive/inbox/<sid>[.n].jsonl의 세션 id."""
    out: Set[str] = set()
    for sub in ("inbox", "archive/inbox"):
        base = Path(brain_root) / sub
        for path in base.glob("*.jsonl") if base.is_dir() else []:
            if not path.name.startswith("."):
                out.add(path.name.split(".", 1)[0])
    return out


def note_sessions(meta: dict, real: Set[str]) -> Set[str]:
    """노트(관찰·교정)의 근거 세션 중 실제로 있는 것. 필드가 없으면 빈 집합 (2c 결정 4)."""
    return set(id_list(meta.get("sessions"))) & real


@dataclass
class ObsScore:
    score: int
    sessions: Set[str]
    days: Set[str]


def observation_points(meta: dict) -> int:
    """관찰 하나의 점수: weight(1–3, 아니면 1) × explicit이면 2 (D19)."""
    w = meta.get("weight")
    weight = w if isinstance(w, int) and not isinstance(w, bool) and 1 <= w <= 3 else 1
    return weight * (2 if meta.get("explicit") is True else 1)


def observation_score(observations: List[dict], real: Set[str]) -> ObsScore:
    """D19 점수. 실제 세션을 나눠 갖는 관찰은 같은 세션의 반복이라 묶어서 가장 큰 점수 하나만 센다.
    실제 세션이 없는 관찰은 저마다 하나로 센다(점수에는 넣고 세션 수·날에는 넣지 않는다)."""
    parent = list(range(len(observations)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: Dict[str, int] = {}
    sessions: Set[str] = set()
    days: Set[str] = set()
    for i, meta in enumerate(observations):
        mine = note_sessions(meta, real)
        sessions |= mine
        if mine:
            d = to_date(meta.get("created"))
            if d is not None:
                days.add(d.isoformat())
        for sid in mine:
            if sid in owner:
                parent[find(i)] = find(owner[sid])
            else:
                owner[sid] = i
    best: Dict[int, int] = {}
    for i, meta in enumerate(observations):
        root = find(i)
        best[root] = max(best.get(root, 0), observation_points(meta))
    return ObsScore(sum(best.values()), sessions, days)


# ---- 고치기 전 사본 ----

def _versions(root: Path, note_id: str) -> List[Tuple[dict, str]]:
    base = Path(root) / "archive" / "versions" / note_id
    out = []
    for path in sorted(base.glob("*.json")) if base.is_dir() else []:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            out.append((data, path.relative_to(root).as_posix()))
    return out


def last_tier_move(root: Path, note_id: str, tz: Optional[tzinfo]) -> Optional[Tuple[datetime, str]]:
    """가장 최근 계층 이동(move_tier 사본)의 시각과 사본 경로. 승급 제외(2b가 move_tier로 되돌림)·버튼 강등이
    여기 남는다. 승급 점수는 그 뒤만 센다 (D76)."""
    best: Optional[Tuple[datetime, str]] = None
    for data, rel in _versions(root, note_id):
        if data.get("action") != "move_tier":
            continue
        at = to_datetime(str(data.get("saved_at") or ""), tz)
        if at is not None and (best is None or at >= best[0]):
            best = (at, rel)
    return best


def moved_by_run(root: Path, note_id: str, run_id: str) -> bool:
    """이 run(버튼 답이면 answer-<qid>)이 그 노트의 계층을 옮겼나. 옮길 때 남긴 move_tier 사본으로 본다."""
    return any(data.get("action") == "move_tier" and data.get("run_id") == run_id
               for data, _ in _versions(root, note_id))


def update_count(root: Path, note_id: str) -> int:
    return sum(1 for data, _ in _versions(root, note_id) if data.get("action") == "update")


def sessions_at(root: Path, version: str) -> Set[str]:
    """고치기 전 사본 내용의 frontmatter sessions (그때 이미 있던 근거 세션)."""
    try:
        data = json.loads((Path(root) / version).read_text(encoding="utf-8"))
        meta, _ = parse(str(data.get("content") or ""))
    except (OSError, ValueError, FrontmatterError, AttributeError):
        return set()
    return set(id_list(meta.get("sessions")))


# ---- 제외 ----

def exclusion_index(cfg: Config) -> Dict[str, List[dict]]:
    """지금 제외 중인 항목을 노트 id별로 (2b sb.exclude.active_exclusions로만 읽는다)."""
    from sb.exclude import active_exclusions
    out: Dict[str, List[dict]] = {}
    for row in active_exclusions(cfg):
        if row.get("note_id"):
            out.setdefault(str(row["note_id"]), []).append(row)
    return out


def exclusion_times(rows: List[dict], tz: Optional[tzinfo], stages: Optional[Tuple[str, ...]] = None) -> List[datetime]:
    out = []
    for row in rows:
        if stages is not None and row.get("stage") not in stages:
            continue
        at = to_datetime(str(row.get("at") or ""), tz)
        if at is not None:
            out.append(at)
    return out


def activity(note: Note, usage: Usage, exclusions: List[dict], tz: Optional[tzinfo]) -> date:
    """미사용 판정 시각: created·modified·마지막 사용(read 포함)·그 노트의 제외 중 가장 최근 날 (D43, D73).
    제외를 넣는 것은 미사용 보관을 제외한 노트를 다음 날 다시 보관하지 않으려는 것이다 (D76)."""
    days = [to_date(note.meta.get("created")), to_date(note.meta.get("modified"))]
    if note.id in usage.last:
        days.append(usage.last[note.id].date())
    days += [t.date() for t in exclusion_times(exclusions, tz)]
    known = [d for d in days if d is not None]
    return max(known) if known else date.min
