"""보고 항목 제외 (D76, D80): 제외 답장을 LLM으로 해석하고, NoteStore로 그 항목을 "하기 전"으로 되돌린다.

제외 처리 표 (ReportItem.action 기준):
- create → store.archive(note_id, "제외")                  이미 된 상태: 노트가 archive/ 안
- move_tier → store.move_tier(note_id, <prev_path의 계층>)   이미 된 상태: 노트가 그 계층
  (restore가 아니라 move_tier인 것은 승급 뒤 고친 내용을 잃지 않으려는 것이다)
- update·archive·restore → store.restore(item.version)       이미 된 상태: 노트가 보관본 경로에 보관본 내용 그대로

항목마다 "이미 된 상태"면 노트를 건드리지 않는다. 그래서 어디서 끊겨도 다시 처리하면 같은 결과다.
쓰는 순서는 노트 → state/excluded.jsonl(이미 그 상태면 쓰지 않음) → 보고 표시이고, 보고 표시가 마지막이다.
보고 표시가 있으면 그 항목은 끝난 것이다.

되돌리기(undo): 제외 op가 남긴 보관본(undo_version)으로 restore하고 보고 표시를 지운다.

state/excluded.jsonl 줄: {"v":1,"op":"exclude"|"undo","date","n","stage","action","note_id","title","type",
"reason","undo_version","reply_ts","device","at"}. 지금 제외 중인지는 (date, n)별 마지막 줄의 op로 본다.
2a·2c는 active_exclusions()로 읽는다.

이 모듈은 표준 라이브러리만 쓴다(D89).
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from sb.config import Config
from sb.fsio import append_jsonl
from sb.notes import TIERS, NoteStore, OpError
from sb.report import Report, ReportItem
from sb.state import state_dir

EXCLUDED = "excluded.jsonl"
NO_REASON = "이유 없음"


def excluded_path(cfg: Config) -> Path:
    return state_dir(cfg) / EXCLUDED


@dataclass
class ItemResult:
    n: int
    ok: bool
    kind: str  # "excluded" | "undone" | "skip" | "error"
    text: str  # 되짚는 답의 한 조각


def _read_lines(cfg: Config) -> List[dict]:
    path = excluded_path(cfg)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    out = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("op") in ("exclude", "undo"):
            out.append(row)
    return out


def _last_by_item(rows: List[dict]) -> Dict[Tuple[str, int], dict]:
    last: Dict[Tuple[str, int], dict] = {}
    for row in rows:
        try:
            last[(str(row["date"]), int(row["n"]))] = row
        except (KeyError, TypeError, ValueError):
            continue
    return last


def active_exclusions(cfg: Config) -> List[dict]:
    """지금 제외 중인 항목(줄). 2a·2c가 "사용자가 뺀 것" 예시로 읽는다."""
    return [row for row in _last_by_item(_read_lines(cfg)).values() if row.get("op") == "exclude"]


def _last_exclude(cfg: Config, date: str, n: int) -> Optional[dict]:
    found = None
    for row in _read_lines(cfg):
        if row.get("op") == "exclude" and str(row.get("date")) == date and row.get("n") == n:
            found = row
    return found


def find_version(root: Path, note_id: str, action: str) -> Optional[str]:
    """archive/versions/<note_id>/에서 action으로 남긴 가장 최근 보관본(저장소 기준 상대 경로).
    제외 op 뒤에 끊겨 그 op가 돌려준 version을 잃었을 때 다시 찾는 데 쓴다."""
    folder = Path(root) / "archive" / "versions" / note_id
    best: Optional[Tuple[tuple, str]] = None
    if not folder.is_dir():
        return None
    for f in folder.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            if data.get("action") != action:
                continue
            key = (datetime.fromisoformat(str(data.get("saved_at"))), str(data.get("run_id")), int(data.get("seq", 0)))
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        rel = f.relative_to(root).as_posix()
        if best is None or key > best[0]:
            best = (key, rel)
    return best[1] if best else None


def _tier_of(rel: Optional[str]) -> Optional[str]:
    if not rel:
        return None
    top = rel.split("/", 1)[0]
    return top if top in TIERS else None


def _current_rel(store: NoteStore, note_id: str) -> Optional[str]:
    path = store.ids.get(note_id)
    return store.rel(path) if path is not None else None


def _matches_version(store: NoteStore, note_id: str, version: str) -> bool:
    """노트가 보관본 경로에 보관본 내용 그대로 있는가."""
    try:
        saved = json.loads((store.root / version).read_text(encoding="utf-8"))
        rel_path, content = saved["path"], saved["content"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    path = store.ids.get(note_id)
    if path is None or store.rel(path) != rel_path:
        return False
    try:
        return path.read_text(encoding="utf-8") == content
    except (OSError, UnicodeDecodeError):
        return False


def _revert(store: NoteStore, item: ReportItem) -> Tuple[Optional[str], str]:
    """항목을 하기 전으로 되돌리고 (undo_version, 제외 op action)을 돌려준다. 이미 된 상태면 노트를 건드리지 않고
    그 op가 남긴 보관본을 찾아 돌려준다. 할 수 없으면 OpError."""
    if item.action == "create":
        rel = _current_rel(store, item.note_id)
        if rel is None:
            raise OpError(f"노트를 찾지 못함: {item.note_id}")
        if rel.split("/", 1)[0] == "archive":
            return find_version(store.root, item.note_id, "archive"), "archive"
        return store.archive(item.note_id, "제외").version, "archive"
    if item.action == "move_tier":
        back = _tier_of(item.prev_path)
        if back is None:
            raise OpError(f"원래 계층을 알 수 없음: {item.prev_path}")
        rel = _current_rel(store, item.note_id)
        if rel is None:
            raise OpError(f"노트를 찾지 못함: {item.note_id}")
        if _tier_of(rel) == back:
            return find_version(store.root, item.note_id, "move_tier"), "move_tier"
        return store.move_tier(item.note_id, back).version, "move_tier"
    if item.action in ("update", "archive", "restore"):
        if not item.version:
            raise OpError("되돌릴 보관본 없음")
        if _matches_version(store, item.note_id, item.version):
            return find_version(store.root, item.note_id, "restore"), "restore"
        return store.restore(item.version).version, "restore"
    raise OpError(f"제외할 수 없는 항목 종류: {item.action}")


def _find_item(report: Report, n: int) -> Optional[ReportItem]:
    for item in report.items:
        if item.n == n:
            return item
    return None


def _label(item: ReportItem) -> str:
    return f"{item.n}번 {item.title}"


def _line(cfg: Config, op: str, report: Report, item: ReportItem, reason: str, undo_version: Optional[str],
          reply_ts: str, device: str, now: datetime) -> dict:
    return {"v": 1, "op": op, "date": report.date, "n": item.n, "stage": item.stage, "action": item.action,
            "note_id": item.note_id, "title": item.title, "type": item.type, "reason": reason,
            "undo_version": undo_version, "reply_ts": reply_ts, "device": device, "at": now.isoformat()}


def exclude_item(cfg: Config, store: NoteStore, report: Report, n: int, reason: str, *, reply_ts: str,
                 device: str, now: datetime) -> ItemResult:
    """항목 n을 제외한다. report는 부르는 쪽 객체를 고친다(루틴의 오늘 보고면 ctx.report를 넘긴다).
    노트 op의 OpError는 그 항목만 실패(ok=False)로 돌려준다. OSError는 그대로 낸다(저장소 문제)."""
    item = _find_item(report, n)
    if item is None:
        return ItemResult(n, False, "error", f"{n}번은 이 보고에 없음")
    if item.excluded is not None:
        last = _last_by_item(_read_lines(cfg)).get((report.date, n))
        if last is not None and last.get("op") == "exclude" and last.get("reply_ts") == reply_ts:
            return ItemResult(n, True, "excluded", f"{_label(item)} ({item.excluded})")  # 끊긴 같은 답장의 다시 처리
        return ItemResult(n, True, "skip", f"{_label(item)}은 이미 제외됨")
    reason = reason.strip() or NO_REASON
    try:
        undo_version, _ = _revert(store, item)
    except OpError as e:
        return ItemResult(n, False, "error", f"{_label(item)}: {e}")
    last = _last_by_item(_read_lines(cfg)).get((report.date, n))
    if last is None or last.get("op") != "exclude":
        append_jsonl(excluded_path(cfg), _line(cfg, "exclude", report, item, reason, undo_version, reply_ts,
                                               device, now))
    item.excluded = reason
    report.write()
    return ItemResult(n, True, "excluded", f"{_label(item)} ({reason})")


def undo_item(cfg: Config, store: NoteStore, report: Report, n: int, *, reply_ts: str, device: str,
              now: datetime) -> ItemResult:
    """항목 n의 제외를 되돌린다."""
    item = _find_item(report, n)
    if item is None:
        return ItemResult(n, False, "error", f"{n}번은 이 보고에 없음")
    if item.excluded is None:
        last = _last_by_item(_read_lines(cfg)).get((report.date, n))
        if last is not None and last.get("op") == "undo" and last.get("reply_ts") == reply_ts:
            return ItemResult(n, True, "undone", _label(item))  # 끊긴 같은 답장의 다시 처리
        return ItemResult(n, False, "error", f"{_label(item)}은 제외되지 않음")
    row = _last_exclude(cfg, report.date, n)
    version = row.get("undo_version") if row else None
    if not version:
        return ItemResult(n, False, "error", f"{_label(item)}: 되돌릴 보관본 없음")
    try:
        if not _matches_version(store, item.note_id, version):
            store.restore(version)
    except OpError as e:
        return ItemResult(n, False, "error", f"{_label(item)}: {e}")
    last = _last_by_item(_read_lines(cfg)).get((report.date, n))
    if last is not None and last.get("op") == "exclude":
        append_jsonl(excluded_path(cfg), _line(cfg, "undo", report, item, str(row.get("reason") or ""), version,  # type: ignore[union-attr]
                                               reply_ts, device, now))
    item.excluded = None
    report.write()
    return ItemResult(n, True, "undone", _label(item))


# ---- 제외 답장 해석 (D80: LLM은 판단만, JSON으로) ----

PROMPT_PATH = Path(__file__).parent / "prompts" / "exclude.md"
LLM_LIMITS = {"model": "sonnet", "max_turns": 3, "timeout": 180}
INTERPRET_SCHEMA = {
    "type": "object",
    "properties": {
        "exclude": {"type": "array", "items": {
            "type": "object",
            "properties": {"n": {"type": "integer"}, "reason": {"type": "string"}},
            "required": ["n", "reason"]}},
        "undo": {"type": "array", "items": {"type": "integer"}},
        "unclear": {"type": "string"},
    },
    "required": ["exclude", "undo", "unclear"],
}


@dataclass
class Plan:
    exclude: List[Tuple[int, str]]
    undo: List[int]
    rejected: List[str]  # 거부한 요청마다 되짚는 한 줄
    unclear: str

    def empty(self) -> bool:
        return not self.exclude and not self.undo


def _item_line(item: ReportItem) -> str:
    line = f"{item.n}. [{item.stage}/{item.action}] {item.title} — {item.reason}"
    if item.excluded is not None:
        line += f" (제외됨: {item.excluded})"
    return line


def _history_line(row: dict) -> str:
    parts = []
    if row.get("excluded"):
        parts.append("제외 " + ", ".join(str(n) for n in row["excluded"]))
    if row.get("undone"):
        parts.append("되돌림 " + ", ".join(str(n) for n in row["undone"]))
    return f"- 답장 {row.get('reply_ts')}: {' / '.join(parts) if parts else '반영한 것 없음'}"


def build_prompt(report: Report, reply_text: str, history: List[dict]) -> str:
    template = PROMPT_PATH.read_text(encoding="utf-8")
    items = "\n".join(_item_line(i) for i in sorted(report.items, key=lambda i: i.n)) or "(없음)"
    hist = "\n".join(_history_line(r) for r in history) or "(없음)"
    return (template.replace("<<DATE>>", report.date).replace("<<ITEMS>>", items)
            .replace("<<HISTORY>>", hist).replace("<<REPLY>>", reply_text))


def _int(v: object) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def interpret(llm: Callable, report: Report, reply_text: str, history: List[dict]) -> Plan:
    """답장을 해석해 검사한 Plan을 돌려준다. LlmError는 그대로 낸다(부르는 쪽이 다음에 다시 본다).
    알아볼 수 없는 요청, 없는 번호, 제외와 되돌리기에 함께 든 번호는 그 번호만 rejected로 뺀다."""
    data = llm(build_prompt(report, reply_text, history), INTERPRET_SCHEMA, **LLM_LIMITS).data
    data = data if isinstance(data, dict) else {}
    rejected: List[str] = []
    want_ex: List[Tuple[int, str]] = []
    for e in data.get("exclude") or []:
        n = _int(e.get("n")) if isinstance(e, dict) else None
        reason = e.get("reason") if isinstance(e, dict) else None
        if n is None or not isinstance(reason, str):
            rejected.append(f"알아볼 수 없는 제외 요청: {json.dumps(e, ensure_ascii=False)}")
            continue
        if n not in [x for x, _ in want_ex]:
            want_ex.append((n, reason.strip()))
    want_undo: List[int] = []
    for u in data.get("undo") or []:
        n = _int(u)
        if n is None:
            rejected.append(f"알아볼 수 없는 되돌리기 요청: {json.dumps(u, ensure_ascii=False)}")
            continue
        if n not in want_undo:
            want_undo.append(n)
    items = {i.n: i for i in report.items}
    both = {n for n, _ in want_ex} & set(want_undo)
    rejected += [f"{n}번: 제외와 되돌리기를 함께 요청함" for n in sorted(both)]
    # "이미 제외됨"·"제외되지 않음"처럼 지금 상태에 달린 검사는 여기서 하지 않고 exclude_item·undo_item이 lock 안에서 한다.
    # 끊긴 답장을 다시 해석할 때 그 답장이 이미 반영한 번호를 거부하지 않게 하려는 것이다.
    exclude = [(n, reason) for n, reason in want_ex if n not in both and n in items]
    undo = [n for n in want_undo if n not in both and n in items]
    rejected += [f"{n}번은 이 보고에 없음" for n in [x for x, _ in want_ex] + want_undo
                 if n not in both and n not in items]
    unclear = data.get("unclear")
    return Plan(exclude, undo, rejected, "" if unclear is None else str(unclear).strip())
