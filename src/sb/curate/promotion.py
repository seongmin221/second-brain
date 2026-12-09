"""루틴 8단계: 단기기억 → 장기기억 승급 (D74, D81).

스크립트가 문턱으로 후보를 고르고(아래 표), LLM이 내용을 보고 올릴지 정한다. 점수는 since 뒤만 센다:
since = max(90일 전, 마지막 계층 이동(승급 제외·버튼 강등), "올리지 않음" 답한 날, 승급 제외한 시각) (D76).
| 종류 | 문턱 |
| 패턴 | since 뒤에 만든 근거 관찰 점수 ≥ 12, 서로 다른 날 ≥ 3, 확인하지 않은 최근 반증 없음 |
| 교정 | 실제로 있는 근거 세션 중 마지막 계층 이동·skip 때 없던 것 ≥ 2 (sessions 없는 옛 교정은 0) |
| 일반 노트·기각 | since 뒤 사용 점수(applied 1, marked 3) ≥ 3 |
| 어느 종류든 | since 뒤 marked가 있으면 문턱 없이 후보 |
장기 인덱스가 상한을 넘게 되면 올리지 않고 "Y를 내리고 X를 올릴까요?"를 묻는다(자동으로 내리지 않음).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from sb.curate.answers import PROMOTE_FULL_OPTIONS, josa
from sb.curate.decisions import read_decisions
from sb.curate.demotion import DownGate
from sb.curate.facts import (Usage, activity, exclusion_index, exclusion_times, folder, id_list, last_tier_move,
                             load_notes, note_sessions, note_type, observation_score, read_usage,
                             real_sessions, sessions_at, to_date)
from sb.curate.indexes import important_fits, important_notes
from sb.curate.journal import Plan, begin, save_and_commit
from sb.messenger import Question, new_qid
from sb.notes import Note
from sb.routine import RunContext, StepResult

SCORE_DAYS = 90
PROMOTE_PATTERN_SCORE = 12
PROMOTE_PATTERN_DAYS = 3
COUNTER_RECENT_DAYS = 90
PROMOTE_USAGE = 3
PROMOTE_CORRECTION_SESSIONS = 2
PROMOTE_PER_DAY = 10
PROMOTE_CANDIDATES = 20
MAX_FULL_QUESTIONS = 3
GENERAL = ("fact", "howto", "lesson", "principle", "reference", "rejected")
TEMPLATE = Path(__file__).resolve().parent.parent / "prompts" / "curate_promote.md"

STR = {"type": "string"}
RESPONSE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["decisions"], "properties": {
    "decisions": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                             "required": ["id", "promote", "reason"],
                                             "properties": {"id": STR, "promote": {"type": "boolean"},
                                                            "reason": STR}}}}}


class BadResponse(ValueError):
    pass


@dataclass
class Candidate:
    note: Note
    rank: Tuple[int, int]  # (marked, 점수) 큰 것부터
    why: str


def _since(ctx: RunContext, note: Note, decisions: dict, excl: Dict[str, List[dict]]) -> Tuple[datetime, Set[str]]:
    """(점수를 셀 시작 시각, 그때 이미 있던 근거 세션)."""
    tz = ctx.now.tzinfo
    since = ctx.now - timedelta(days=SCORE_DAYS)
    baseline: Set[str] = set()
    moved = last_tier_move(ctx.cfg.brain_root, note.id, tz)
    if moved is not None:
        since = max(since, moved[0])
        baseline |= sessions_at(ctx.cfg.brain_root, moved[1])
    skip = decisions["skip"].get(note.id)
    if isinstance(skip, dict):
        day = to_date(skip.get("date"))
        if day is not None:
            since = max(since, datetime.combine(day, time(), tz) + timedelta(days=1))  # 답한 날의 사용은 이미 봤다
        baseline |= set(id_list(skip.get("sessions")))
    for at in exclusion_times(excl.get(note.id, []), tz, ("promote",)):
        since = max(since, at)
    return since, baseline


def candidates(ctx: RunContext, notes: Dict[str, Note], usage: Usage, decisions: dict,
               excl: Dict[str, List[dict]]) -> List[Candidate]:
    store = ctx.store
    real = real_sessions(ctx.cfg.brain_root)
    recent = (ctx.now - timedelta(days=COUNTER_RECENT_DAYS)).date()
    out: List[Candidate] = []
    for n in notes.values():
        t = note_type(n)
        if folder(store, n) != "base" or t in ("observation", "project", ""):
            continue
        since, baseline = _since(ctx, n, decisions, excl)
        marked = usage.marked_since(n.id, since)
        score, why = 0, ""
        if t == "pattern":
            evidence = [notes[o] for o in id_list(n.meta.get("evidence")) if o in notes]
            fresh = [o.meta for o in evidence if (to_date(o.meta.get("created")) or recent) >= since.date()]
            s = observation_score(fresh, real)
            ack = set(decisions["counter_ack"].get(n.id) or [])
            counter = [o for o in id_list(n.meta.get("counter_evidence"))
                       if o not in ack and o in notes and (to_date(notes[o].meta.get("created")) or recent) >= recent]
            ok = s.score >= PROMOTE_PATTERN_SCORE and len(s.days) >= PROMOTE_PATTERN_DAYS and not counter
            score, why = s.score, f"근거 {s.score}점·{len(s.days)}일" + (f", 최근 반증 {len(counter)}건" if counter else "")
        elif t == "correction":
            new = note_sessions(n.meta, real) - baseline
            ok = len(new) >= PROMOTE_CORRECTION_SESSIONS
            score, why = len(new), f"서로 다른 세션 {len(new)}개에서 나옴"
        elif t in GENERAL:
            score = usage.score(n.id, since)
            ok = score >= PROMOTE_USAGE
            why = f"최근 사용 점수 {score}"
        else:
            continue
        if ok or marked:
            out.append(Candidate(n, (int(marked), score), why + (", 사용자가 중요하다고 함" if marked else "")))
    out.sort(key=lambda c: (-c.rank[0], -c.rank[1], c.note.id))
    return out


def build_prompt(ctx: RunContext, cands: List[Candidate], exclusions: List[dict]) -> str:
    rows = "\n".join(f"- {c.note.id} | {note_type(c.note)} | {ctx.store.rel(c.note.path)} | {c.why}" for c in cands)
    ex = "\n".join(f"- {' '.join(str(x.get('title') or '').split())}: "
                   f"{' '.join(str(x.get('reason') or '이유 없음').split())}" for x in exclusions) or "(없음)"
    text = TEMPLATE.read_text(encoding="utf-8")
    for key, value in (("today", ctx.today), ("brain", str(ctx.cfg.brain_root)), ("candidates", rows),
                       ("exclusions", ex)):
        text = text.replace("{{" + key + "}}", value)
    return text


def _pick_down(imp: List[Note], usage: Usage, excl, ctx: RunContext, gate: DownGate) -> Optional[Note]:
    """내릴 후보(demotion.DownGate가 허락한 장기 노트) 중 최근 사용 점수가 낮고 오래 안 쓴 것."""
    since = ctx.now - timedelta(days=SCORE_DAYS)
    pool = [n for n in imp if gate.ok(n)]
    pool.sort(key=lambda n: (usage.score(n.id, since), activity(n, usage, excl.get(n.id, []), ctx.now.tzinfo), n.id))
    return pool[0] if pool else None


def promote(ctx: RunContext) -> StepResult:
    done = begin(ctx, "promote")
    if done is not None:
        return done
    notes = load_notes(ctx.store, ctx.log)
    usage = read_usage(ctx.cfg.brain_root, ctx.now.tzinfo)
    excl = exclusion_index(ctx.cfg)
    decisions = read_decisions(ctx.cfg)
    cands = candidates(ctx, notes, usage, decisions, excl)[:PROMOTE_CANDIDATES]
    plan = Plan(ctx.store)
    if not cands:
        save_and_commit(ctx, "promote", "promote", plan)
        return StepResult("ok", "승급 후보 없음", {"candidates": 0, "calls": 0, "promoted": 0, "questions": 0})
    from sb.exclude import active_exclusions
    exclusions = [x for x in active_exclusions(ctx.cfg) if x.get("stage") == "promote"]
    data = ctx.llm(build_prompt(ctx, cands, exclusions), RESPONSE_SCHEMA).data
    if not isinstance(data, dict) or not isinstance(data.get("decisions"), list):
        raise BadResponse("승급 응답의 모양이 틀림")
    by_id = {c.note.id: c for c in cands}
    chosen: Dict[str, str] = {}
    seen: Set[str] = set()
    for d in data["decisions"]:
        nid = str(d.get("id")) if isinstance(d, dict) else ""
        if nid not in by_id:
            plan.errors.append(f"승급: 후보가 아닌 id ({nid})")
        elif nid in seen:
            plan.errors.append(f"승급: 같은 후보에 두 번 답함 ({nid})")
        else:
            seen.add(nid)
            if d.get("promote") is True:
                chosen[nid] = " ".join(str(d.get("reason") or "").split()) or by_id[nid].why
    already = sum(1 for i in ctx.report.items if i.stage == "promote" and i.action == "move_tier")
    room = max(0, PROMOTE_PER_DAY - already)
    order = [c for c in cands if c.note.id in chosen]
    if len(order) > room:
        plan.notes.append(f"승급: 하루 {PROMOTE_PER_DAY}건을 넘어 {len(order) - room}건은 다음 정리에서")
    imp = important_notes(ctx.store, notes)
    raised = len(decisions["lines_raised"])
    gate = DownGate(ctx, plan, decisions)
    promoted = questions = 0
    for c in order[:room]:
        n, reason = c.note, chosen[c.note.id]
        if important_fits(imp + [n], raised):
            # 열린 자리 부족 질문의 X라도 자리가 났으면 대가 없이 올린다. 그 질문에 나중에 "바꾸기"로 답해도
            # X가 이 답으로 오른 것이 아니므로 Y는 그대로다(answers의 바꾸기 효과). 보고에 그렇게 적는다.
            plan.add_move(n.id, "important", reason)
            if n.id in gate.full_x:
                plan.notes.append(f"승급: {n.path.stem} — 자리가 나서 올림. 열린 자리 부족 질문의 답은 다른 노트를 내리지 않음")
            imp.append(n)
            promoted += 1
            continue
        if n.id in gate.asked or questions >= MAX_FULL_QUESTIONS:
            continue
        y = _pick_down(imp, usage, excl, ctx, gate)
        if y is None:
            plan.notes.append(f"승급: {n.path.stem} — 장기기억 자리가 없고 내릴 노트도 없음")
            continue
        text = (f"장기기억 자리가 부족합니다. {josa(n.path.stem, '을를')} 올리려면 {josa(y.path.stem, '을를')} "
                f"내릴까요? (올리는 이유: {reason})")
        plan.add_question(Question(new_qid("promote_full", ctx.now), "promote_full", text, PROMOTE_FULL_OPTIONS,
                                   {"x": n.id, "y": y.id, "x_title": n.path.stem, "y_title": y.path.stem,
                                    "reason": reason, "x_sessions": id_list(n.meta.get("sessions"))}),
                          about=(n.id, y.id))
        questions += 1
    result = save_and_commit(ctx, "promote", "promote", plan)
    moved = result.count("move_tier")
    return StepResult("ok", f"승급 {moved} · 자리 질문 {questions} · 거부 {len(result.errors)}",
                      {"candidates": len(cands), "calls": 1, "promoted": moved, "questions": questions,
                       "rejected": len(result.errors)})
