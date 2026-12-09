"""판단 저장(pending)과 멱등 적용 (2a 결정 1, D1).

LLM 판단을 marks.json의 pending에 먼저 적고 적용한다. 끊기면 다음 실행이 LLM을 다시 부르지 않고 같은 pending을
다시 적용한다. 그래서 적용은 처음이든 다시든 같은 함수이고, op마다 "이미 됐는가"를 파일로 판정한다.
- create: pending에 미리 정한 id(NoteStore.reserve_id)가 이미 있으면 됐다.
- update: 대상 노트의 지금 글 해시가 저장 때의 해시(before)와 다르면 됐다. 그때의 고치기 전 사본은
  archive/versions/<id>/ 중 content 해시가 before인 것이다.
op 하나의 OpError는 남기고 계속, 쓰기 OSError는 남은 op를 멈추고 ApplyAborted (리뷰 3-8 계약).
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from sb.extract.prompt import Chunk, Prepared
from sb.notes import Applied, ApplyAborted, CreateOp, NoteStore, OpError, parse_op


def text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _file_sha(path: Path) -> str:
    return text_sha(Path(path).read_text(encoding="utf-8"))  # NoteStore가 사본에 남기는 글과 같은 읽기


def make_pending(prepared: Prepared, chunk: Chunk, store: NoteStore, run_id: str, now: datetime,
                 exclusion_keys: Optional[List[str]] = None) -> dict:
    ids: List[Optional[str]] = []
    before: List[Optional[str]] = []
    for raw in prepared.ops:
        if raw.get("op") == "create":
            ids.append(store.reserve_id())
            before.append(None)
        else:
            ids.append(None)
            path = store.ids.get(str(raw.get("id")))
            try:
                before.append(_file_sha(path) if path is not None else None)
            except (OSError, UnicodeDecodeError):
                before.append(None)  # 적용할 때 store.update가 같은 이유로 OpError를 낸다
    return {"run_id": run_id, "saved_at": now.isoformat(timespec="seconds"),
            "segments": [{"sid": s.sid, "head": s.session.head, "from": s.start, "to": s.end}
                         for s in chunk.segments],
            "ops": prepared.ops, "ids": ids, "before": before, "events": prepared.events,
            "errors": prepared.errors, "warnings": prepared.warnings, "exclusions": list(exclusion_keys or [])}


class PendingAborted(ApplyAborted):
    """ApplyAborted에 op마다의 reason을 더한 것. applied·errors 계약은 그대로다."""

    def __init__(self, done: List[Tuple[Applied, str]], errors: List[str]):
        super().__init__([a for a, _ in done], errors)
        self.done = done


def find_version(store: NoteStore, note_id: str, before: str) -> Optional[str]:
    """고치기 전 사본 중 content 해시가 before인 것(이름순 마지막)의 상대 경로."""
    folder = store.root / "archive" / "versions" / note_id
    if not folder.is_dir():
        return None
    found = None
    for path in sorted(folder.glob("*.json")):
        try:
            content = json.loads(path.read_text(encoding="utf-8")).get("content")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(content, str) and text_sha(content) == before:
            found = store.rel(path)
    return found


def _done(action: str, store: NoteStore, note_id: str, version: Optional[str]) -> Applied:
    note = store.get(note_id)
    return Applied(action, note_id, store.rel(note.path), None, version, note.path.stem, str(note.meta.get("type", "")))


def apply_pending(pending: dict, store: NoteStore,
                  log=None) -> Tuple[List[Tuple[Applied, str]], List[str]]:
    """(Applied, reason) 목록과 오류. 다시 불러도 같은 결과를 돌려주고 이미 된 op는 쓰지 않는다.
    store는 scan한 것이어야 한다(루틴이 단계 전에 scan한다)."""
    done: List[Tuple[Applied, str]] = []
    errors: List[str] = list(pending.get("errors") or [])
    ops = pending.get("ops") or []
    ids = pending.get("ids") or [None] * len(ops)
    befores = pending.get("before") or [None] * len(ops)
    for i, raw in enumerate(ops):
        try:
            op = parse_op(raw)
            if isinstance(op, CreateOp):
                note_id = ids[i]
                if note_id in store.ids:
                    applied = _done("create", store, note_id, None)
                else:
                    applied = store.create(op, note_id=note_id)
            else:
                path = store.ids.get(op.id)
                before = befores[i]
                if path is not None and before is not None and _file_sha(path) != before:
                    version = find_version(store, op.id, before)
                    if version is None and log is not None:
                        log(f"추출: {op.id}는 이미 고친 것으로 보지만 고치기 전 사본을 찾지 못함")
                    applied = _done("update", store, op.id, version)
                else:
                    applied = store.update(op)
            done.append((applied, str(raw.get("reason", ""))))
        except OpError as e:
            errors.append(f"적용 {i + 1}: {e}")
        except OSError as e:
            errors.append(f"적용 {i + 1}: {type(e).__name__}: {e}")
            if i + 1 < len(ops):
                errors.append(f"적용 {i + 2}–{len(ops)}: 앞 쓰기 실패로 하지 않음")
            raise PendingAborted(done, errors) from e
    return done, errors
