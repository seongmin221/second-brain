"""매일 보고: 항목 번호, 보고 노트(reports/<date>.md), 메신저 요약 글 (D75, D76).

번호는 장기와 단기를 통틀어 날짜별로 하나다. 같은 날 두 번째 실행(앞 실행이 실패)은 앞 번호를 두고 이어서 매긴다.
보고 노트는 루틴이 만들고 손으로 고치지 않는다(D22). 2b는 state/reports/<date>.json에서 번호로 항목을 찾는다.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional

from sb import __version__
from sb.config import Config
from sb.fsio import atomic_write_text
from sb.notes import Applied
from sb.state import StateError, read_json, state_dir, write_json

STAGES = ("promote", "extract", "patterns", "lint", "archive", "demote")
_SHORT_STAGES = ("extract", "patterns")
_CURATE_STAGES = (("lint", "lint"), ("archive", "보관"), ("demote", "강등"))
# 단기기억 소제목: type 묶음 순서
_GROUPS = (
    ("관찰", ("observation",)),
    ("패턴", ("pattern",)),
    ("지식", ("fact", "howto", "lesson", "principle", "reference")),
    ("교정", ("correction",)),
    ("기각", ("rejected",)),
    ("일지", ("project",)),
)
_ACTION_LABEL = {"create": "만듦", "update": "고침", "move_tier": "옮김", "archive": "보관", "restore": "되돌림"}
_PURPOSE_LABEL = {"personal": "개인", "work": "회사"}


@dataclass
class ReportItem:
    stage: str
    action: str
    note_id: str
    title: str
    type: str
    reason: str
    path: str
    prev_path: Optional[str]
    version: Optional[str]
    n: int = 0
    excluded: Optional[str] = None


_ITEM_FIELDS = tuple(ReportItem.__dataclass_fields__)


def _item_from(d: dict) -> ReportItem:
    return ReportItem(**{k: d.get(k) for k in _ITEM_FIELDS if k in d})


def reports_dir(cfg: Config) -> Path:
    return state_dir(cfg) / "reports"


def _json_path(cfg: Config, date: str) -> Path:
    return reports_dir(cfg) / f"{date}.json"


def _group_of(note_type: str) -> str:
    for label, types in _GROUPS:
        if note_type in types:
            return label
    return "기타"


class Report:
    def __init__(self, cfg: Config, date: str, device: Optional[str], run_id: Optional[str]):
        self.cfg = cfg
        self.date = date
        self.device = device
        self.run_id = run_id
        data = read_json(_json_path(cfg, date)) or {}
        self.items: List[ReportItem] = [_item_from(d) for d in data.get("items", []) if isinstance(d, dict)]
        self.runs: List[dict] = list(data.get("runs", []))
        self.failures: List[dict] = list(data.get("failures", []))
        self.notes: List[dict] = list(data.get("notes", []))
        # 같은 날 여러 실행의 보고 메시지 ref를 모두 둔다 (리뷰 3-4). 이전 형식 message_ref(문자열)도 읽는다
        refs = data.get("message_refs")
        old = data.get("message_ref")
        self.message_refs: List[str] = [str(r) for r in refs] if isinstance(refs, list) else ([str(old)] if old else [])
        rooms = data.get("thread_rooms")
        # Works: 보고 원글 키 → 스레드 방 (설계 6.3). Slack에서는 비어 있다
        self.thread_rooms: Dict[str, str] = ({str(k): str(v) for k, v in rooms.items() if v}
                                             if isinstance(rooms, dict) else {})
        if run_id is not None and not any(r.get("run_id") == run_id for r in self.runs):
            self.runs.append({"run_id": run_id, "device": device, "sb_version": __version__})

    # ---- 모으기 ----

    def add(self, stage: str, applied: Applied, reason: str) -> ReportItem:
        if stage not in STAGES:
            raise ValueError(f"모르는 보고 단계: {stage!r}")
        item = ReportItem(stage, applied.action, applied.note_id, applied.title, applied.type, reason,
                          applied.path, applied.prev_path, applied.version)
        self.items.append(item)
        return item

    def fail(self, step: str, reason: str) -> None:
        self.failures.append({"run_id": self.run_id, "step": step, "reason": reason})

    def note(self, text: str) -> None:
        """보고 노트 "## 실행" 절에 한 줄을 더한다 (예: 충돌 사본)."""
        self.notes.append({"run_id": self.run_id, "text": text})

    def is_empty(self) -> bool:
        return not self.items and not self.failures and not self.notes

    # ---- 번호와 저장 ----

    def finalize(self) -> List[ReportItem]:
        last = max((i.n for i in self.items), default=0)
        fresh = [i for i in self.items if not i.n]
        fresh.sort(key=lambda i: STAGES.index(i.stage))  # 안정 정렬: 같은 단계 안에서는 더한 순서
        for item in fresh:
            last += 1
            item.n = last
        self.items.sort(key=lambda i: i.n)
        self._save()
        return list(self.items)

    def save(self) -> None:
        """번호를 매기지 않고 저장한다. 다시 읽으면 번호 없는 항목이고, 보고를 쓸 때 finalize가 단계 순서로 번호를
        매긴다. 단계가 중간에 끊겨도 그때까지 더한 항목을 잃지 않게 한다 (2a D1)."""
        self._save()

    def _save(self) -> None:
        write_json(_json_path(self.cfg, self.date), {
            "v": 1, "date": self.date, "purpose": self.cfg.purpose, "runs": self.runs,
            "items": [asdict(i) for i in self.items], "failures": self.failures, "notes": self.notes,
            "message_refs": self.message_refs, "thread_rooms": self.thread_rooms})

    def md_path(self) -> Path:
        return self.cfg.brain_root / "reports" / f"{self.date}.md"

    def write(self) -> Path:
        self.finalize()
        path = self.md_path()
        atomic_write_text(path, self.render_markdown())
        return path

    def add_message_ref(self, ref: str, thread_room: Optional[str] = None) -> None:
        if ref not in self.message_refs:
            self.message_refs.append(ref)
        if thread_room:
            self.thread_rooms[ref] = thread_room
        self._save()

    # ---- 글 ----

    def _label(self) -> str:
        return _PURPOSE_LABEL.get(self.cfg.purpose, self.cfg.purpose)

    def _line(self, item: ReportItem, prefix: str = "") -> str:
        line = f"{item.n}. [[{item.title}]] — {prefix}{item.reason}"
        if item.excluded is not None:
            line += f" (제외됨: {item.excluded})"
        return line

    def render_markdown(self) -> str:
        items = sorted(self.items, key=lambda i: i.n)
        out = [f"# {self.date} 보고 ({self._label()})", ""]
        promote = [i for i in items if i.stage == "promote"]
        if promote:
            out += ["## 장기기억 승급"] + [self._line(i) for i in promote] + [""]
        short = [i for i in items if i.stage in _SHORT_STAGES]
        if short:
            out.append("## 단기기억")
            labels = [g for g, _ in _GROUPS] + ["기타"]
            for label in labels:
                group = [i for i in short if _group_of(i.type) == label]
                if group:
                    out += [f"### {label}"] + [self._line(i) for i in group]
            out.append("")
        curate = [i for i in items if i.stage in dict(_CURATE_STAGES)]
        if curate:
            out.append("## 정리 (lint·보관)")
            for i in curate:
                prefix = "강등" if i.stage == "demote" else _ACTION_LABEL.get(i.action, i.action)
                out.append(self._line(i, f"{prefix}: "))
            out.append("")
        out.append("## 실행")
        for r in self.runs:
            out.append(f"- 기기 {r.get('device')}, sb {r.get('sb_version', '?')}, 실행 {r.get('run_id')}")
        for n in self.notes:
            out.append(f"- {n.get('text')}")
        for f in self.failures:
            out.append(f"- 실패: {f.get('step')} ({f.get('reason')})")
        return "\n".join(out) + "\n"

    def summary_text(self, inbox_bytes: Optional[int]) -> str:
        items = sorted(self.items, key=lambda i: i.n)
        month, day = (int(x) for x in self.date.split("-")[1:3])
        out = [f"📒 Second Brain ({self._label()}) {month}/{day}"]
        promote = [i for i in items if i.stage == "promote"]
        out.append(f"장기기억 승급 {len(promote)}건")
        out += [f" {i.n}. {i.title} — {i.reason}" for i in promote]
        short = [i for i in items if i.stage in _SHORT_STAGES]
        counts = [(label, sum(1 for i in short if _group_of(i.type) == label))
                  for label in [g for g, _ in _GROUPS] + ["기타"]]
        line = f"단기기억 {len(short)}건"
        parts = [f"{label} {c}" for label, c in counts if c]
        if parts:
            line += f" ({' · '.join(parts)})"
        rest = [i.n for i in items if i.stage != "promote"]
        if rest:
            lo, hi = min(rest), max(rest)
            line += f" — {lo}–{hi}번은 첨부 파일" if lo != hi else f" — {lo}번은 첨부 파일"
        out.append(line)
        curate = [(label, sum(1 for i in items if i.stage == stage)) for stage, label in _CURATE_STAGES]
        total = sum(c for _, c in curate)
        if total:
            out.append(f"정리 {total}건 ({' · '.join(f'{label} {c}' for label, c in curate if c)})")
        out += [f"⚠️ {n.get('text', '')}" for n in self.notes]
        out.append(f"수집함 {inbox_bytes / 1_000_000:.1f}MB" if inbox_bytes is not None else "수집함 알 수 없음")
        out.append(f"📎 {self.date}.md")
        return "\n".join(out)


def load_items(cfg: Config, date: str) -> Dict[int, ReportItem]:
    return {i.n: i for i in Report(cfg, date, None, None).items if i.n}


def thread_room_of(cfg: Config, ref: str) -> Optional[str]:
    """Works 보고 원글 키의 스레드 방. 보고 JSON에 없으면 None."""
    folder = reports_dir(cfg)
    if not folder.is_dir():
        return None
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            data = read_json(path)
        except StateError:
            continue
        rooms = (data or {}).get("thread_rooms")
        if isinstance(rooms, dict) and rooms.get(ref):
            return str(rooms[ref])
    return None


def find_by_message_ref(cfg: Config, ref: str) -> Optional[str]:
    """보고 메시지 ref로 그 보고의 날짜를 찾는다 (봇이 스레드 답장을 그날 보고에 잇는 데 쓴다)."""
    folder = reports_dir(cfg)
    if not folder.is_dir():
        return None
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            data = read_json(path)
        except StateError:
            continue
        if data and (ref in (data.get("message_refs") or []) or data.get("message_ref") == ref):
            return str(data.get("date") or path.stem)
    return None


def mark_excluded(cfg: Config, date: str, n: int, reason: str) -> None:
    """항목 n에 제외 표시를 하고 보고 노트를 다시 쓴다 (2b가 쓴다). 없는 번호는 KeyError."""
    report = Report(cfg, date, None, None)
    for item in report.items:
        if item.n == n:
            item.excluded = reason
            break
    else:
        raise KeyError(f"{date} 보고에 {n}번이 없음")
    report.write()
