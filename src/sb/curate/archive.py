"""루틴 7단계: 사용 기록 집계, 단기기억 보관(D73), 대체 보관, 강등 질문(D40, D81).

LLM을 부르지 않는다. 사용 기록은 facts.read_usage가 매번 파일에서 다시 센다(저장하지 않음).
- 미사용 보관: base/·projects/의 보관 안 된 노트(pinned 제외). 활동 시각은 created·modified·마지막 사용·그 노트의 제외 중
  가장 최근(facts.activity). 제외를 넣으므로 보관을 제외한 노트는 그 뒤 다시 UNUSED_DAYS가 지나야 보관한다(D76).
- 관찰은 살아 있는 패턴의 근거·반증이면 보관하지 않는다. 그 관찰을 쓰던 패턴이 보관됐으면 그 날부터 OBSERVATION_DAYS를 잰다.
- 작업 일지는 마지막 `### 날짜` 일지(없으면 modified)로 잰다.
- 대체 보관: 보관 안 된 노트의 supersedes가 가리키는 노트(계층 무관). 대체 보관을 제외했으면 다시 하지 않는다(D76).
- 강등 질문: 장기 노트가 UNUSED_DAYS 동안 안 쓰였거나, 장기 인덱스가 상한을 넘을 때. 자동으로 내리지 않는다.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Dict, List, Set, Tuple

from sb.curate.answers import DEMOTE_OPTIONS, RAISE_OPTION, josa, recheck_answers
from sb.curate.decisions import read_decisions
from sb.curate.facts import (Usage, activity, exclusion_index, exclusion_times, folder, id_list, journal_last_date,
                             load_notes, note_type, read_usage, to_date)
from sb.curate.indexes import important_notes, lines_cap, measure, render_important
from sb.curate.journal import Plan, begin, save_and_commit
from sb.messenger import Question, new_qid, open_questions
from sb.notes import Note
from sb.routine import RunContext, StepResult

UNUSED_DAYS = 90
OBSERVATION_DAYS = 365
PROJECT_DAYS = 90
KEEP_DAYS = 90
MAX_DEMOTE_QUESTIONS = 5
SCORE_DAYS = 90  # 강등 순서에 쓰는 최근 사용 점수 기간


def _days(d: date, today: date) -> int:
    return (today - d).days if d != date.min else 99999


def _pattern_refs(store, notes: Dict[str, Note]) -> Tuple[Set[str], Dict[str, date]]:
    """(살아 있는 패턴의 근거·반증 관찰, 보관된 패턴이 쓰던 관찰 → 그 패턴의 보관 날)."""
    live: Set[str] = set()
    archived: Dict[str, date] = {}
    for n in notes.values():
        if note_type(n) != "pattern":
            continue
        refs = id_list(n.meta.get("evidence")) + id_list(n.meta.get("counter_evidence"))
        if folder(store, n) != "archive":
            live.update(refs)
            continue
        at = to_date(n.meta.get("archived_at"))
        for o in refs:
            if at is not None and (o not in archived or at > archived[o]):
                archived[o] = at
    return live, archived


def _archive_rules(ctx: RunContext, plan: Plan, notes: Dict[str, Note], usage: Usage,
                   excl: Dict[str, List[dict]]) -> Tuple[int, int]:
    store, tz, today = ctx.store, ctx.now.tzinfo, ctx.now.date()
    superseded = unused = 0
    for n in notes.values():  # 대체 먼저: 미사용보다 구체적인 이유
        if folder(store, n) == "archive":
            continue
        for target in id_list(n.meta.get("supersedes")):
            t = notes.get(target)
            if t is None or t.id == n.id or t.id in plan.touched or folder(store, t) == "archive":
                continue
            if t.meta.get("pinned") is True or note_type(t) == "project":
                continue
            if any(r.get("stage") == "archive" for r in excl.get(t.id, [])):
                continue  # 사용자가 이 보관을 뺐다 (D76)
            plan.add_archive(t.id, "대체", f"{josa(n.path.stem, '이가')} 대체함")
            superseded += 1
    live, archived_refs = _pattern_refs(store, notes)
    for n in notes.values():
        if folder(store, n) not in ("base", "projects") or n.id in plan.touched or n.meta.get("pinned") is True:
            continue
        t = note_type(n)
        last = activity(n, usage, excl.get(n.id, []), tz)
        if t == "observation":
            if n.id in live:
                continue
            if n.id in archived_refs:
                last = max(last, archived_refs[n.id])
            limit = OBSERVATION_DAYS
        elif t == "project":
            journal = journal_last_date(n.body) or to_date(n.meta.get("modified")) or date.min
            last = max([journal] + [t_.date() for t_ in exclusion_times(excl.get(n.id, []), tz)])
            limit = PROJECT_DAYS
        elif t:
            limit = UNUSED_DAYS
        else:
            continue
        days = _days(last, today)
        if days > limit:
            what = "새 일지가" if t == "project" else "사용·수정이"
            plan.add_archive(n.id, "미사용", f"{days}일 동안 {what} 없음 (기준 {limit}일)")
            unused += 1
    return superseded, unused


def _demote_questions(ctx: RunContext, plan: Plan, notes: Dict[str, Note], usage: Usage,
                      excl: Dict[str, List[dict]], decisions: dict) -> int:
    store, tz, today = ctx.store, ctx.now.tzinfo, ctx.now.date()
    asked = {str(q.payload.get("note_id")) for q in open_questions(ctx.cfg, ctx.log) if q.kind == "demote"}
    keep_after = (today - timedelta(days=KEEP_DAYS)).isoformat()
    kept = {nid for nid, d in decisions["keep"].items() if str(d) >= keep_after}
    imp = [n for n in important_notes(store, notes) if n.id not in plan.touched]
    movable = [n for n in imp if n.meta.get("pinned") is not True and n.id not in kept]
    last = {n.id: activity(n, usage, excl.get(n.id, []), tz) for n in movable}
    since = ctx.now - timedelta(days=SCORE_DAYS)
    wanted: List[Tuple[Note, str, bool]] = []
    for n in sorted(movable, key=lambda n: (last[n.id], n.id)):
        days = _days(last[n.id], today)
        if days > UNUSED_DAYS:
            wanted.append((n, f"{days}일 동안 쓰지 않음", False))
    cap = lines_cap(len(decisions["lines_raised"]))
    text, fits = render_important(imp, cap)
    if not fits:
        lines_over = measure(text)[0] > cap
        rest = list(imp)
        order = sorted(movable, key=lambda n: (usage.score(n.id, since), last[n.id], n.id))
        for n in order:
            if render_important(rest, cap)[1]:
                break
            rest = [r for r in rest if r.id != n.id]
            if all(w[0].id != n.id for w in wanted):
                wanted.append((n, "장기기억 목록이 상한을 넘음", lines_over))
    made = 0
    for n, why, can_raise in wanted:
        if made >= MAX_DEMOTE_QUESTIONS:
            break
        if n.id in asked:
            continue
        options = DEMOTE_OPTIONS + ((RAISE_OPTION,) if can_raise else ())
        text_ = f"장기기억 {josa(n.path.stem, '을를')} 단기기억으로 내릴까요? ({why})"
        plan.add_question(Question(new_qid("demote", ctx.now), "demote", text_, options,
                                   {"note_id": n.id, "title": n.path.stem,
                                    "why": "full" if why.startswith("장기기억") else "unused"}))
        asked.add(n.id)
        made += 1
    return made


def usage_and_archive(ctx: RunContext) -> StepResult:
    rechecked = recheck_answers(ctx.cfg, ctx.now, ctx.log)
    if rechecked:
        ctx.store.scan()
    done = begin(ctx, "usage_archive")
    if done is not None:
        return done
    notes = load_notes(ctx.store, ctx.log)
    usage = read_usage(ctx.cfg.brain_root, ctx.now.tzinfo)
    excl = exclusion_index(ctx.cfg)
    decisions = read_decisions(ctx.cfg)
    plan = Plan(ctx.store)
    superseded, unused = _archive_rules(ctx, plan, notes, usage, excl)
    questions = _demote_questions(ctx, plan, notes, usage, excl, decisions)
    result = save_and_commit(ctx, "usage_archive", "archive", plan)
    archived = result.count("archive")
    return StepResult("ok", f"보관 {archived} (대체 {superseded}) · 강등 질문 {questions}",
                      {"archived": archived, "superseded": superseded, "unused": unused,
                       "demote_questions": questions, "rechecked": len(rechecked), "errors": len(result.errors)})
