"""2a 추출. 루틴 단계 4·5가 부른다. 진입점 이름(extract, close_sessions)은 유지한다.

extract: 수집함의 새 줄을 묶음으로 LLM에 주고, 판단을 먼저 저장(pending)한 뒤 적용한다 (D68–D71, D76, D79, 2a D1).
묶음 하나의 순서: LLM → pending 저장 → 노트 적용 → usage 이벤트 → 보고 저장 → 표시 옮김과 pending 지움(한 번의 쓰기).
어느 지점에서 끊겨도 다음 실행이 pending부터 다시 적용해 같은 결과가 된다(sb.extract.journal).

close_sessions: 완료되고 끝까지 추출된 수집함 파일을 archive/inbox/로 옮긴다 (D70).
"""
from __future__ import annotations

import json
from typing import Dict, List, Set, Tuple

from sb.config import usage_file
from sb.extract.journal import PendingAborted, apply_pending, make_pending
from sb.extract.prompt import (RESPONSE_SCHEMA, Chunk, build_prompt, exclusions, make_chunks, prepare)
from sb.extract.sessions import (Marks, archive_target, archived_paths, is_complete, list_sessions, read_marks, read_session,
                                 start_line, write_marks)
from sb.fsio import append_jsonl, move
from sb.notes import Applied
from sb.routine import RunContext, StepResult

MAX_CALLS = 20


def exclusion_key(x: dict) -> str:
    """제외 항목 하나의 키 (2b excluded.jsonl 줄의 date·n·at)."""
    return json.dumps([x.get("date"), x.get("n"), x.get("at")], ensure_ascii=False)


def _report(ctx: RunContext, done: List[Tuple[Applied, str]]) -> None:
    """보고에 더한다. 같은 항목이 이미 있으면(끊긴 뒤 다시 적용) 더하지 않는다."""
    have = {(i.stage, i.action, i.note_id, i.path, i.version) for i in ctx.report.items}
    for applied, reason in done:
        key = ("extract", applied.action, applied.note_id, applied.path, applied.version)
        if key not in have:
            ctx.report.add("extract", applied, reason)
            have.add(key)


def _commit(ctx: RunContext, marks: Marks, pending: dict, stats: Dict[str, int]) -> None:
    """저장된 판단 하나를 끝까지 적용한다. 처음이든 끊긴 뒤 다시든 같다."""
    try:
        done, errors = apply_pending(pending, ctx.store, log=ctx.log)
    except PendingAborted as e:  # ApplyAborted 계약: 적용한 것은 보고에 넣고 다시 낸다 (리뷰 3-8)
        _report(ctx, e.done)
        ctx.report.save()
        for err in e.errors:
            ctx.log(f"추출 오류: {err}")
        raise
    for ev in pending.get("events") or []:  # 다시 덧붙여도 같은 줄이다(근거 줄의 ts). 2c가 한 번으로 센다
        append_jsonl(usage_file(ctx.cfg), ev)
    _report(ctx, done)
    ctx.report.save()
    for seg in pending.get("segments") or []:
        marks.sessions[seg["sid"]] = {"line": seg["to"], "head": seg["head"],
                                      "updated": ctx.now.isoformat(timespec="seconds")}
    marks.exclusions_seen += [k for k in pending.get("exclusions") or [] if k not in marks.exclusions_seen]
    marks.pending = None
    write_marks(ctx.cfg, marks)  # 표시를 옮기는 쓰기와 pending을 지우는 쓰기는 하나다
    created = sum(1 for a, _ in done if a.action == "create")
    updated = sum(1 for a, _ in done if a.action == "update")
    span = ", ".join(f"{s['sid']}:{s['from']}-{s['to']}" for s in pending.get("segments") or []) or "-"
    ctx.log(f"추출 묶음 {span}: 만듦 {created} · 고침 {updated} · 거부 {len(errors)} · 이벤트 "
            f"{len(pending.get('events') or [])}")
    for a, _ in done:
        ctx.log(f"추출 {a.action}: {a.note_id} {a.path}")
    for err in errors:
        ctx.log(f"추출 오류: {err}")
    warnings = pending.get("warnings") or []
    for w in warnings:
        ctx.log(f"추출 경고: {w}")
    stats["created"] += created
    stats["updated"] += updated
    stats["rejected"] += len(errors)
    stats["warnings"] += len(warnings)
    stats["events"] += len(pending.get("events") or [])
    stats["sessions"] += len({s["sid"] for s in pending.get("segments") or []})


def extract(ctx: RunContext) -> StepResult:
    """수집함 → 단기기억 (D68–D71, D76)."""
    cfg = ctx.cfg
    marks = read_marks(cfg)
    stats: Dict[str, int] = {"sessions": 0, "created": 0, "updated": 0, "rejected": 0, "warnings": 0, "events": 0,
                             "calls": 0}
    if marks.pending is not None:  # 앞 실행이 끊김: LLM을 다시 부르지 않고 저장된 판단부터 끝낸다
        ctx.log("추출: 앞 실행이 남긴 판단을 다시 적용")
        _commit(ctx, marks, marks.pending, stats)
    sessions = [read_session(p) for p in list_sessions(cfg.brain_root)]
    chunks = make_chunks([(s, start_line(marks, s)) for s in sessions])
    examples = exclusions(cfg)
    seen: Set[str] = set(marks.exclusions_seen)
    new_ex = [x for x in examples if exclusion_key(x) not in seen]
    if new_ex:  # 새로 제외된 항목은 첫 묶음에서 관찰로 판단한다 (D76)
        if chunks:
            chunks[0].new_exclusions = new_ex
        else:
            chunks = [Chunk([], new_ex)]
    for chunk in chunks[:MAX_CALLS]:
        result = ctx.llm(build_prompt(chunk, cfg, ctx.today, examples), RESPONSE_SCHEMA)
        stats["calls"] += 1
        prepared = prepare(result.data, chunk, ctx.store)
        pending = make_pending(prepared, chunk, ctx.store, ctx.run_id, ctx.now,
                               [exclusion_key(x) for x in chunk.new_exclusions])
        marks.pending = pending
        write_marks(cfg, marks)
        _commit(ctx, marks, pending, stats)
    left = {seg.sid for chunk in chunks[MAX_CALLS:] for seg in chunk.segments}
    if stats["rejected"]:
        ctx.report.note(f"추출: 거부 {stats['rejected']}건 (로그 참고)")
    if left:
        ctx.report.note(f"추출: 남은 수집함 {len(left)}세션, 다음 실행에서 이어서")
    stats["left"] = len(left)
    if not stats["calls"] and not stats["sessions"]:
        return StepResult("ok", "새 수집함 없음", stats)
    return StepResult("ok", f"세션 {stats['sessions']}개, 만듦 {stats['created']} · 고침 {stats['updated']}"
                            f" · 거부 {stats['rejected']}", stats)


def _archived_head(root, sid: str, mark: object) -> bool:
    head = mark.get("head") if isinstance(mark, dict) else None
    return head is not None and any(read_session(p).head == head for p in archived_paths(root, sid))


def close_sessions(ctx: RunContext) -> StepResult:
    """완료되고 끝까지 추출된 수집함 파일을 archive/inbox/로 옮긴다 (D70)."""
    root = ctx.cfg.brain_root
    marks = read_marks(ctx.cfg)
    busy = {s.get("sid") for s in (marks.pending or {}).get("segments") or []}
    closed: List[str] = []
    for path in list_sessions(root):
        s = read_session(path)
        if s.sid in busy or s.partial or start_line(marks, s) != len(s.lines) or not is_complete(s, ctx.now):
            continue
        dst = archive_target(root, s.sid)
        move(path, dst)
        marks.sessions.pop(s.sid, None)
        closed.append(s.sid)
        ctx.log(f"세션 정리: {s.sid} → {dst.relative_to(root).as_posix()}")
    # 옮긴 뒤 표시를 지우기 전에 끊기면 표시가 남는다. 그 표시가 가리키던 파일(첫 줄 지문이 같음)이 archive/inbox/에
    # 있을 때만 지운다. inbox 파일이 잠깐 안 보인다고 지우면 처음부터 다시 추출하게 되기 때문이다
    stale = [sid for sid, m in marks.sessions.items()
             if not (root / "inbox" / f"{sid}.jsonl").exists() and _archived_head(root, sid, m)]
    for sid in stale:
        marks.sessions.pop(sid)
    if closed or stale:
        write_marks(ctx.cfg, marks)
    return StepResult("ok", f"옮긴 세션 {len(closed)}개", {"closed": len(closed)})
