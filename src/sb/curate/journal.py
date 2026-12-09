"""정리 계획 저장(pending)과 멱등 적용 (2c 결정 5, D1).

단계(패턴·보관·승급·lint)는 계획(action 목록)을 만들고 state/curate/journal.json의 pending에 먼저 적은 뒤 적용한다.
끊기면 다음 실행이 LLM을 다시 부르지 않고 같은 pending을 다시 적용한다. 적용은 처음이든 다시든 같은 함수이고,
action마다 "이미 됐는가"를 파일로 판정한다.
- create: 미리 정한 id(NoteStore.reserve_id)가 이미 있으면 됐다.
- update: 대상 파일 해시가 계획 때의 해시(before)와 다르면 됐다.
- archive: 대상이 archive/ 안에 있으면 됐다.
- move_tier: 대상이 이미 목표 계층 폴더에 있으면 됐다.
됐으면 archive/versions/<id>/에서 content 해시가 before인 사본을 찾아 보고에 잇는다(2a find_version).
마지막 쓰기 하나가 pending 지우기와 "오늘 끝낸 단계"(done)를 함께 쓴다. 오늘 끝낸 단계는 다시 하지 않는다.
op 하나의 OpError는 남기고 계속, 쓰기 OSError는 남은 action을 멈추고 CurateAborted (리뷰 3-8 계약).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from sb.config import Config
from sb.curate.decisions import apply_changes
from sb.curate.facts import note_text, read_note
from sb.extract.journal import find_version, text_sha
from sb.messenger import Question, question_from_dict, question_to_dict, record_question
from sb.notes import Applied, ApplyAborted, CreateOp, NoteStore, OpError, UpdateOp, parse_op
from sb.routine import RunContext, StepResult
from sb.state import read_json, state_dir, write_json


def journal_path(cfg: Config) -> Path:
    return state_dir(cfg) / "curate" / "journal.json"


@dataclass
class Journal:
    date: str
    done: List[str] = field(default_factory=list)
    pending: Optional[dict] = None
    last: Dict[str, str] = field(default_factory=dict)  # 단계 → 마지막으로 끝낸 날 (패턴 갱신이 "새 관찰"을 가린다)


def read_journal(cfg: Config, today: str) -> Journal:
    """없으면 빈 것. 깨졌으면 StateError(추측하지 않고 단계 실패). done은 오늘 것만."""
    data = read_json(journal_path(cfg))
    if not data:
        return Journal(today)
    done = [str(s) for s in data.get("done") or []] if data.get("date") == today else []
    pending = data.get("pending") if isinstance(data.get("pending"), dict) else None
    last = {str(k): str(v) for k, v in data.get("last").items()} if isinstance(data.get("last"), dict) else {}
    return Journal(today, done, pending, last)


def write_journal(cfg: Config, j: Journal) -> None:
    write_json(journal_path(cfg), {"v": 1, "date": j.date, "done": j.done, "pending": j.pending, "last": j.last})


class CurateAborted(ApplyAborted):
    """ApplyAborted에 action마다의 reason을 더한 것. applied·errors 계약은 그대로다."""

    def __init__(self, done: List[Tuple[Applied, str]], errors: List[str]):
        super().__init__([a for a, _ in done], errors)
        self.done = done


def _sha(store: NoteStore, note_id: str) -> str:
    return text_sha(note_text(store, note_id))  # 읽지 못하면 OpError (facts의 판정)


class Plan:
    """단계가 만드는 계획. 쓰지 않고 모으기만 한다. 바꿀 노트의 지금 해시를 before로 적는다.

    claimed는 이 계획이 이미 정한 노트(바꾸기로 했거나, 근거로 붙였거나, 질문으로 물은 것)다 (리뷰 1 #4·#6).
    후보 풀은 계획 전 스냅샷에서 계산되므로, 뒤 선택은 반드시 free()로 앞 선택을 본다. 그래서 한 계획 안에서
    노트 하나는 많아야 한 번 쓰인다(옮김·보관·고침·질문 대상 중 하나). 관찰을 패턴 근거로 쓰는 것만은 (관찰, 패턴 종류)
    단위다: 종류가 다르면 한 관찰이 여러 패턴의 근거가 될 수 있다(사용자 결정 2026-12-09).
    group이 같은 action은 앞 것이 실패하면 뒤 것을 하지 않는다(합치기: keep을 못 고치면 drop을 보관하지 않음, #3)."""

    def __init__(self, store: NoteStore):
        self.store = store
        self.actions: List[dict] = []
        self.questions: List[dict] = []
        self.decisions: List[list] = []
        self.errors: List[str] = []
        self.notes: List[str] = []
        self.claimed: Dict[str, str] = {}  # 노트 id → 무엇으로 정했나
        self.claimed_kinds: Set[Tuple[str, str]] = set()  # (관찰 id, 패턴 종류): 그 종류의 패턴 근거로 씀

    def claim(self, note_id: str, role: str, kind: Optional[str] = None) -> None:
        """kind가 있으면 그 종류의 패턴 근거로만 정한다(관찰). 없으면 노트 자체를 정한다."""
        if kind is None:
            self.claimed.setdefault(note_id, role)
        else:
            self.claimed_kinds.add((note_id, kind))

    def free(self, note_id: str, kind: Optional[str] = None) -> bool:
        if note_id in self.claimed:
            return False
        return kind is None or (note_id, kind) not in self.claimed_kinds

    def _before(self, note_id: str) -> Optional[str]:
        try:
            return _sha(self.store, note_id)
        except OpError:
            return None  # 적용할 때 NoteStore가 같은 이유로 OpError를 낸다

    def _add(self, action: dict, note_id: str, role: str, group: Optional[str]) -> None:
        if group is not None:
            action["group"] = group
        self.actions.append(action)
        self.claim(note_id, role)

    def add_create(self, op: dict, reason: str) -> str:
        note_id = self.store.reserve_id()
        self._add({"do": "create", "op": op, "id": note_id, "reason": reason}, note_id, "create", None)
        return note_id

    def add_update(self, op: dict, reason: str, group: Optional[str] = None) -> None:
        note_id = str(op.get("id"))
        self._add({"do": "update", "op": op, "before": self._before(note_id), "reason": reason}, note_id, "update",
                  group)

    def add_archive(self, note_id: str, why: str, reason: str, group: Optional[str] = None) -> None:
        self._add({"do": "archive", "id": note_id, "why": why, "before": self._before(note_id), "reason": reason},
                  note_id, "archive", group)

    def add_move(self, note_id: str, to: str, reason: str) -> None:
        self._add({"do": "move_tier", "id": note_id, "to": to, "before": self._before(note_id), "reason": reason},
                  note_id, "move", None)

    def add_question(self, q: Question, about: Tuple[str, ...] = ()) -> None:
        """about: 질문이 다루는 노트. 같은 계획의 뒤 선택이 그 노트를 다시 고르지 않는다."""
        self.questions.append(question_to_dict(q))
        for note_id in about:
            self.claim(note_id, "ask")

    def decide(self, *change: str) -> None:
        self.decisions.append(list(change))

    def to_pending(self, step: str, stage: str, ctx: RunContext) -> dict:
        return {"step": step, "stage": stage, "date": ctx.today, "run_id": ctx.run_id,
                "saved_at": ctx.now.isoformat(timespec="seconds"), "actions": self.actions,
                "questions": self.questions, "decisions": self.decisions, "errors": self.errors,
                "notes": self.notes}


# ---- 적용 ----

def _note_applied(store: NoteStore, action: str, note_id: str, version: Optional[str],
                  prev: Optional[str] = None) -> Applied:
    note = read_note(store, note_id)  # 읽지 못하면 OpError: 그 action만 오류 (리뷰 1 #2)
    return Applied(action, note_id, store.rel(note.path), prev, version, note.path.stem,
                   str(note.meta.get("type", "")))


def _version_path(store: NoteStore, version: Optional[str]) -> Optional[str]:
    """고치기 전 사본에 적힌 그때 노트 경로 (archive·move_tier의 prev_path)."""
    if version is None:
        return None
    try:
        return str(json.loads((store.root / version).read_text(encoding="utf-8")).get("path") or "") or None
    except (OSError, ValueError, AttributeError):
        return None


def _found(store: NoteStore, note_id: str, before: Optional[str], log) -> Optional[str]:
    version = find_version(store, note_id, before) if before else None
    if version is None and log is not None:
        log(f"정리: {note_id}는 이미 된 것으로 보지만 고치기 전 사본을 찾지 못함")
    return version


def apply_action(store: NoteStore, action: dict, log=None) -> Applied:
    """action 하나. 이미 됐으면 쓰지 않고 그 결과를 만든다. OpError·OSError는 그대로 낸다."""
    do = action.get("do")
    if do == "create":
        op = parse_op(action.get("op"))
        if not isinstance(op, CreateOp):
            raise OpError("create action의 op가 create가 아님")
        note_id = str(action.get("id"))
        if note_id in store.ids:
            return _note_applied(store, "create", note_id, None)
        return store.create(op, note_id=note_id)
    if do == "update":
        op = parse_op(action.get("op"))
        if not isinstance(op, UpdateOp):
            raise OpError("update action의 op가 update가 아님")
        path, before = store.ids.get(op.id), action.get("before")
        if path is not None and before is not None and _sha(store, op.id) != before:
            return _note_applied(store, "update", op.id, _found(store, op.id, before, log))
        return store.update(op)
    note_id = str(action.get("id"))
    path = store.ids.get(note_id)
    if do == "archive":
        if path is not None and store.rel(path).split("/", 1)[0] == "archive":
            version = _found(store, note_id, action.get("before"), log)
            return _note_applied(store, "archive", note_id, version, _version_path(store, version))
        return store.archive(note_id, str(action.get("why")))
    if do == "move_tier":
        to = str(action.get("to"))
        if path is not None and store.rel(path).split("/", 1)[0] == to:
            version = _found(store, note_id, action.get("before"), log)
            return _note_applied(store, "move_tier", note_id, version, _version_path(store, version))
        return store.move_tier(note_id, to)
    raise OpError(f"모르는 action: {do!r}")


def add_to_report(ctx: RunContext, stage: str, done: List[Tuple[Applied, str]]) -> None:
    """보고에 더한다. 같은 항목이 이미 있으면(끊긴 뒤 다시 적용) 더하지 않는다."""
    have = {(i.stage, i.action, i.note_id, i.path, i.version) for i in ctx.report.items}
    for applied, reason in done:
        key = (stage, applied.action, applied.note_id, applied.path, applied.version)
        if key not in have:
            ctx.report.add(stage, applied, reason)
            have.add(key)


def _report_note(ctx: RunContext, text: str) -> None:
    if not any(n.get("text") == text for n in ctx.report.notes):
        ctx.report.note(text)


@dataclass
class Committed:
    done: List[Tuple[Applied, str]]
    errors: List[str]

    def count(self, action: str) -> int:
        return sum(1 for a, _ in self.done if a.action == action)


def commit(ctx: RunContext, journal: Journal, pending: dict) -> Committed:
    """저장된 계획 하나를 끝까지 적용한다. 처음이든 끊긴 뒤 다시든 같다."""
    stage, step = str(pending.get("stage")), str(pending.get("step"))
    done: List[Tuple[Applied, str]] = []
    errors: List[str] = list(pending.get("errors") or [])
    actions = pending.get("actions") or []
    failed_groups = set()
    for i, action in enumerate(actions):
        group = action.get("group")
        if group is not None and group in failed_groups:
            errors.append(f"적용 {i + 1}: 같은 묶음의 앞 action이 실패해 하지 않음")
            continue
        try:
            done.append((apply_action(ctx.store, action, ctx.log), str(action.get("reason", ""))))
        except OpError as e:  # 노트·action 하나의 문제: 남기고 계속 (facts.read_note의 판정)
            errors.append(f"적용 {i + 1}: {e}")
            if group is not None:
                failed_groups.add(group)
        except OSError as e:  # ApplyAborted 계약: 적용한 것은 보고에 넣고 다시 낸다 (리뷰 3-8)
            errors.append(f"적용 {i + 1}: {type(e).__name__}: {e}")
            if i + 1 < len(actions):
                errors.append(f"적용 {i + 2}–{len(actions)}: 앞 쓰기 실패로 하지 않음")
            add_to_report(ctx, stage, done)
            ctx.report.save()
            for err in errors:
                ctx.log(f"정리 {step} 오류: {err}")
            raise CurateAborted(done, errors) from e
    add_to_report(ctx, stage, done)
    for text in pending.get("notes") or []:
        _report_note(ctx, str(text))
    if errors:
        _report_note(ctx, f"정리 {step}: 거부 {len(errors)}건 (로그 참고)")
    if done or errors or pending.get("notes"):
        ctx.report.save()
    for q in pending.get("questions") or []:
        record_question(ctx.cfg, question_from_dict(q))  # 이미 있으면 그대로 (qid는 계획 때 정함)
    apply_changes(ctx.cfg, pending.get("decisions") or [], ctx.today)
    journal.pending = None
    if pending.get("date") == ctx.today and step not in journal.done:
        journal.done.append(step)
    day = str(pending.get("date") or ctx.today)
    journal.last[step] = max(journal.last.get(step, ""), day)
    write_journal(ctx.cfg, journal)  # pending 지우기와 오늘 끝남 표시는 한 번의 쓰기다
    for a, _ in done:
        ctx.log(f"정리 {step} {a.action}: {a.note_id} {a.path}")
    for err in errors:
        ctx.log(f"정리 {step} 오류: {err}")
    for q in pending.get("questions") or []:
        ctx.log(f"정리 {step} 질문: {q.get('qid')}")
    return Committed(done, errors)


def begin(ctx: RunContext, step: str) -> Optional[StepResult]:
    """단계 첫머리. 앞 실행이 남긴 계획(어느 단계 것이든)을 먼저 끝낸다. 오늘 끝낸 단계면 결과를 돌려준다."""
    journal = read_journal(ctx.cfg, ctx.today)
    if journal.pending is not None:
        ctx.log(f"정리: 앞 실행이 남긴 계획({journal.pending.get('step')})을 다시 적용")
        commit(ctx, journal, journal.pending)
    if step in journal.done:
        return StepResult("ok", "오늘 이미 함", {"already": 1})
    return None


def save_and_commit(ctx: RunContext, step: str, stage: str, plan: Plan) -> Committed:
    journal = read_journal(ctx.cfg, ctx.today)
    pending = plan.to_pending(step, stage, ctx)
    journal.pending = pending
    write_journal(ctx.cfg, journal)
    return commit(ctx, journal, pending)
