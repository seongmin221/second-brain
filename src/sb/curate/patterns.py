"""루틴 6단계: 관찰 → 패턴 (D19, D60).

LLM이 근거로 아직 쓰이지 않은 관찰을 보고 새 패턴을 만들거나 기존 패턴에 근거·반증을 더한다. 스크립트는 근거 점수와
서로 다른 실제 세션 수로 다시 검사한다(문턱 미달·없는 관찰 id·지어낸 세션은 그 판단만 거부).
"어느 패턴의 근거인가"는 패턴의 evidence로 계산한다(관찰의 supports는 쓰지 않음).
반증이 쌓이면(확인하지 않은 반증 점수 COUNTER_ASK 이상) 버튼 질문으로 묻는다(유지·고쳐 쓰기·보관).
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from sb.curate.answers import COUNTER_OPTIONS, josa
from sb.curate.decisions import read_decisions
from sb.curate.facts import (folder, id_list, load_notes, note_sessions, note_type, observation_points,
                             observation_score, real_sessions, to_date, to_datetime)
from sb.curate.journal import Plan, begin, read_journal, save_and_commit
from sb.messenger import Question, new_qid, open_questions
from sb.notes import Note, OpError, parse_op
from sb.routine import RunContext, StepResult

PATTERN_SCORE = 6
PATTERN_SESSIONS = 2
COUNTER_ASK = 3
PROMPT_CHARS = 80_000
TEMPLATE = Path(__file__).resolve().parent.parent / "prompts" / "curate_patterns.md"
# 패턴 종류(설계 "나에 대한 지식"). 관찰 하나는 종류마다 패턴 하나의 근거·반증만 된다(사용자 결정 2026-12-09).
KINDS = ("작업 방식", "성향", "의사결정 방식")

STR = {"type": "string"}
IDS = {"type": "array", "items": STR}
NULLABLE_STR = {"type": ["string", "null"]}
RESPONSE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["new", "updates"], "properties": {
    "new": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                       "required": ["title", "summary", "kind", "body", "evidence", "reason"],
                                       "properties": {"title": STR, "summary": STR,
                                                      "kind": {"type": "string", "enum": list(KINDS)}, "body": STR,
                                                      "evidence": IDS, "tags": IDS, "keywords": IDS,
                                                      "reason": STR}}},
    "updates": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                           "required": ["id", "add_evidence", "add_counter", "summary", "body",
                                                        "reason"],
                                           "properties": {"id": STR, "add_evidence": IDS, "add_counter": IDS,
                                                          "summary": NULLABLE_STR, "body": NULLABLE_STR,
                                                          "reason": STR}}}}}


class BadResponse(ValueError):
    pass


def _union(old: List[str], new: List[str]) -> List[str]:
    out = list(old)
    out += [x for x in new if x not in out]
    return out


def _one(text: object) -> str:
    return " ".join(str(text or "").split())


def pattern_kinds(meta: dict) -> Tuple[str, ...]:
    """패턴이 차지하는 종류. 종류를 알 수 없는(없거나 KINDS 밖인) 옛 패턴은 모든 종류를 차지하는 것으로 본다:
    어느 종류인지 모르므로 그 근거를 다른 패턴에 다시 쓰면 같은 종류의 중복 패턴이 될 수 있다(보수적으로 막음)."""
    kind = _one(meta.get("kind"))
    return (kind,) if kind in KINDS else KINDS


class _View:
    """이 실행이 보는 노트 상태."""

    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self.notes = load_notes(ctx.store, ctx.log)
        self.real = real_sessions(ctx.cfg.brain_root)
        self.decisions = read_decisions(ctx.cfg)
        live = {i: n for i, n in self.notes.items() if folder(ctx.store, n) != "archive"}
        self.obs = {i: n for i, n in live.items() if note_type(n) == "observation"}
        self.patterns = {i: n for i, n in live.items() if note_type(n) == "pattern"}
        self.used: Dict[str, Set[str]] = {}  # 관찰 id → 이미 근거·반증으로 쓰인 패턴 종류
        for p in self.patterns.values():
            for o in id_list(p.meta.get("evidence")) + id_list(p.meta.get("counter_evidence")):
                self.used.setdefault(o, set()).update(pattern_kinds(p.meta))
        # 아직 어느 종류에든 붙일 수 있는 관찰(프롬프트에 싣는 순서). 어느 패턴의 근거도 아닌 관찰이 먼저, 그다음 일부
        # 종류에만 쓰인 관찰. 각각 최근 것부터 (리뷰 3): 관찰이 많아 PROMPT_CHARS를 넘어도 한 번도 근거가 안 된 관찰이
        # 이미 쓰인 관찰에 밀려 영영 빠지지 않게 한다.
        open_obs = [n for i, n in self.obs.items() if len(self.used.get(i, ())) < len(KINDS)]
        newest = sorted(open_obs, key=lambda n: (str(n.meta.get("created", "")), n.id), reverse=True)
        self.unattached = sorted(newest, key=lambda n: n.id in self.used)   # 안정 정렬: 안 쓰인 것 먼저

    def available(self, obs_id: str, kinds: Tuple[str, ...]) -> bool:
        return obs_id in self.obs and not (self.used.get(obs_id, set()) & set(kinds))

    def score(self, ids: List[str]):
        return observation_score([self.notes[o].meta for o in ids if o in self.notes], self.real)


# ---- 프롬프트 ----

def _obs_line(v: _View, n: Note, new_since: Optional[str]) -> str:
    m = n.meta
    new = new_since is None or str(m.get("modified", "")) > new_since  # 같은 날 것은 그날 정리(추출 뒤)가 이미 봤다
    return (f"- {n.id} | {m.get('created', '?')} | {_one(m.get('kind')) or '?'} | weight {observation_points({'weight': m.get('weight')})}"
            f" | {'직접 말함' if m.get('explicit') is True else '-'} | 세션 {len(note_sessions(m, v.real))}"
            f"{' | 새' if new else ''}{_used(v, n.id)} | {n.path.stem} — {_one(m.get('summary'))}")


def _used(v: _View, obs_id: str) -> str:
    kinds = [k for k in KINDS if k in v.used.get(obs_id, ())]
    return f" | 이미 근거: {'·'.join(kinds)}" if kinds else ""


def _pattern_line(v: _View, p: Note) -> str:
    ev, counter = id_list(p.meta.get("evidence")), id_list(p.meta.get("counter_evidence"))
    line = (f"- {p.id} | {p.path.stem} | {_one(p.meta.get('kind')) or '?'} | 근거 {len(ev)}개·{v.score(ev).score}점"
            f" | 반증 {len(counter)}개 — {_one(p.meta.get('summary'))}")
    if p.id in v.decisions["revise"]:
        line += f"\n  → 반증을 반영해 다시 쓰기 (반증: {', '.join(counter) or '없음'})"
    return line


def build_prompt(v: _View, ctx: RunContext, new_since: Optional[str], exclusions: List[dict]) -> Tuple[str, int]:
    """(프롬프트, 담지 못한 관찰 수). 관찰은 최근 것부터 PROMPT_CHARS 안에서."""
    patterns = "\n".join(_pattern_line(v, p) for p in sorted(v.patterns.values(), key=lambda p: p.path.stem)) \
        or "(없음)"
    ex = "\n".join(f"- {_one(x.get('title'))}: {_one(x.get('reason')) or '이유 없음'}" for x in exclusions) or "(없음)"
    text = TEMPLATE.read_text(encoding="utf-8")
    for key, value in (("today", ctx.today), ("brain", str(ctx.cfg.brain_root)), ("patterns", patterns),
                       ("exclusions", ex)):
        text = text.replace("{{" + key + "}}", value)
    room = PROMPT_CHARS - len(text)
    lines: List[str] = []
    for n in v.unattached:
        line = _obs_line(v, n, new_since)
        if len(line) + 1 > room:
            break
        lines.append(line)
        room -= len(line) + 1
    return text.replace("{{observations}}", "\n".join(lines) or "(없음)"), len(v.unattached) - len(lines)


# ---- 검사 ----

def _excluded_patterns(v: _View, exclusions: List[dict]) -> List[tuple]:
    """(그 패턴의 근거 관찰, 제외한 날) — 사용자가 뺀 새 패턴들."""
    out = []
    for row in exclusions:
        if row.get("action") != "create":
            continue
        note = v.notes.get(str(row.get("note_id")))
        at = to_datetime(str(row.get("at") or ""), v.ctx.now.tzinfo)
        if note is not None and at is not None:
            out.append((set(id_list(note.meta.get("evidence"))), at.date()))
    return out


def _take(v: _View, plan: Plan, ids: object, errors: List[str], where: str, own: Set[str],
          kinds: Tuple[str, ...]) -> List[str]:
    """판단이 붙이려는 관찰 중 붙일 수 있는 것. 관찰 하나는 같은 종류 안에서 패턴 하나의 근거·반증만 된다
    (리뷰 1 #6, 사용자 결정 2026-12-09: 종류가 다르면 여러 패턴의 근거가 될 수 있다). 그래서 kinds의 패턴에 이미
    쓰인 관찰과, 이 계획이 kinds로 이미 쓴 관찰(plan.free(o, kind))은 뺀다. own(이 패턴에 이미 있는 것)은
    바뀌는 것이 없으므로 조용히 건너뛴다."""
    out: List[str] = []
    for o in id_list(ids):
        if o in own or o in out:
            continue
        if o not in v.obs:
            errors.append(f"{where}: 없는 관찰 id ({o})")
        elif not v.available(o, kinds) or not all(plan.free(o, k) for k in kinds):
            errors.append(f"{where}: 이미 같은 종류({'·'.join(kinds)}) 패턴의 근거인 관찰 ({o})")
        else:
            out.append(o)
    return out


def check_new(v: _View, plan: Plan, item: dict, excluded: List[tuple], errors: List[str]) -> Optional[dict]:
    title = _one(item.get("title"))
    where = f"새 패턴 '{title}'"
    kind = _one(item.get("kind"))
    if kind not in KINDS:
        errors.append(f"{where}: 모르는 패턴 종류 ({kind or '없음'})")
        return None
    evidence = _take(v, plan, item.get("evidence"), errors, where, set(), (kind,))
    s = v.score(evidence)
    if s.score < PATTERN_SCORE or len(s.sessions) < PATTERN_SESSIONS:
        errors.append(f"{where}: 문턱 미달 {s.score}점·{len(s.sessions)}세션")
        return None
    for old, at in excluded:  # 사용자가 뺀 패턴의 근거를 다시 쓰면 그 뒤 새 관찰이 있어야 한다 (D76)
        if old & set(evidence) and not any((to_date(v.obs[o].meta.get("created")) or date.min) > at
                                           for o in evidence):
            errors.append(f"{where}: 사용자가 뺀 패턴과 근거가 겹치고 그 뒤 새 관찰이 없음")
            return None
    meta = {"kind": kind, "evidence": evidence, "confidence": s.score}
    for key in ("tags", "keywords"):
        if id_list(item.get(key)):
            meta[key] = id_list(item.get(key))
    return {"op": "create", "type": "pattern", "title": title, "summary": _one(item.get("summary")),
            "body": str(item.get("body") or ""), "meta": meta, "reason": _one(item.get("reason")), "project": None}


def check_update(v: _View, plan: Plan, item: dict, errors: List[str]) -> Optional[dict]:
    pid = str(item.get("id"))
    p = v.patterns.get(pid)
    if p is None:
        errors.append(f"패턴 고침: 없는 패턴 id ({pid})")
        return None
    where = f"패턴 '{p.path.stem}'"
    old_ev, old_counter = id_list(p.meta.get("evidence")), id_list(p.meta.get("counter_evidence"))
    own = set(old_ev) | set(old_counter)
    kinds = pattern_kinds(p.meta)
    add_ev = _take(v, plan, item.get("add_evidence"), errors, where, own, kinds)
    add_counter = _take(v, plan, item.get("add_counter"), errors, where, own | set(add_ev), kinds)
    evidence, counter = _union(old_ev, add_ev), _union(old_counter, add_counter)
    meta: dict = {}
    if evidence != old_ev:
        meta["evidence"] = evidence
    if counter != old_counter:
        meta["counter_evidence"] = counter
    confidence = v.score(evidence).score
    if meta and confidence != p.meta.get("confidence"):
        meta["confidence"] = confidence
    summary, body = item.get("summary"), item.get("body")
    if isinstance(summary, str) and _one(summary) and _one(summary) != _one(p.meta.get("summary")):
        meta["summary"] = _one(summary)
    body = body if isinstance(body, str) and body.strip() and body != p.body else None
    if not meta and body is None:
        return None  # 바뀌는 것이 없다: 쓰지 않는다
    return {"op": "update", "id": pid, "meta": meta, "body": body, "reason": _one(item.get("reason"))}


def _claim_obs(plan: Plan, ids: List[str], kinds: Tuple[str, ...]) -> None:
    for o in ids:
        for k in kinds:
            plan.claim(o, "evidence", kind=k)


def _counter_questions(v: _View, plan: Plan, after: Dict[str, List[str]]) -> int:
    asked = {str(q.payload.get("pattern")) for q in open_questions(v.ctx.cfg, v.ctx.log)
             if q.kind == "counter_evidence"}
    made = 0
    for pid, p in sorted(v.patterns.items()):
        if pid in asked or pid in v.decisions["revise"]:
            continue
        ack = set(v.decisions["counter_ack"].get(pid) or [])
        counter = [o for o in after.get(pid, id_list(p.meta.get("counter_evidence"))) if o not in ack and o in v.obs]
        s = v.score(counter)
        if s.score < COUNTER_ASK:
            continue
        text = (f"패턴 {josa(p.path.stem, '이가')} 맞지 않은 결정이 {len(counter)}건({s.score}점) 쌓였습니다. "
                f"유지할까요, 고쳐 쓸까요, 보관할까요?")
        plan.add_question(Question(new_qid("counter_evidence", v.ctx.now), "counter_evidence", text, COUNTER_OPTIONS,
                                   {"pattern": pid, "title": p.path.stem, "counter": counter}), about=(pid,))
        made += 1
    return made


def _needs_llm(v: _View, new_since: Optional[str]) -> bool:
    if v.decisions["revise"] and any(p in v.patterns for p in v.decisions["revise"]):
        return True
    fresh = [n for n in v.unattached if new_since is None or str(n.meta.get("modified", "")) > new_since]
    if not fresh:
        return False  # 지난 정리 뒤 새 관찰이 없다: 같은 입력으로 다시 부르지 않는다
    return bool(v.patterns) or v.score([n.id for n in v.unattached]).score >= PATTERN_SCORE


def update_patterns(ctx: RunContext) -> StepResult:
    done = begin(ctx, "patterns")
    if done is not None:
        return done
    from sb.exclude import active_exclusions
    exclusions = [x for x in active_exclusions(ctx.cfg) if x.get("stage") == "patterns"]
    new_since = read_journal(ctx.cfg, ctx.today).last.get("patterns")
    v = _View(ctx)
    plan = Plan(ctx.store)
    after: Dict[str, List[str]] = {}
    calls = left = 0
    if _needs_llm(v, new_since):
        prompt, left = build_prompt(v, ctx, new_since, exclusions)
        data = ctx.llm(prompt, RESPONSE_SCHEMA).data
        calls = 1
        if not isinstance(data, dict) or not isinstance(data.get("new"), list) or \
                not isinstance(data.get("updates"), list):
            raise BadResponse("패턴 응답의 모양이 틀림")
        excluded = _excluded_patterns(v, exclusions)
        seen: Set[str] = set()
        for item in data["new"]:
            op = check_new(v, plan, item, excluded, plan.errors) if isinstance(item, dict) else None
            if op is not None:
                try:
                    parse_op(op)
                except OpError as e:
                    plan.errors.append(f"새 패턴 '{op['title']}': {e}")
                    continue
                plan.add_create(op, op["reason"])
                _claim_obs(plan, op["meta"]["evidence"], (op["meta"]["kind"],))
        for item in data["updates"]:
            if not isinstance(item, dict):
                continue
            pid = str(item.get("id"))
            if pid in seen:
                plan.errors.append(f"패턴 고침: 같은 패턴을 두 번 고침 ({pid})")
                continue
            seen.add(pid)
            op = check_update(v, plan, item, plan.errors)
            if op is None:
                continue
            try:
                parse_op(op)
            except OpError as e:
                plan.errors.append(f"패턴 고침 {pid}: {e}")
                continue
            plan.add_update(op, op["reason"])
            _claim_obs(plan, op["meta"].get("evidence", []) + op["meta"].get("counter_evidence", []),
                       pattern_kinds(v.patterns[pid].meta))
            if "counter_evidence" in op["meta"]:
                after[pid] = op["meta"]["counter_evidence"]
            if pid in v.decisions["revise"] and op["body"] is not None:
                plan.decide("revise_done", pid, *after.get(pid, id_list(v.patterns[pid].meta.get("counter_evidence"))))
        if left:
            plan.notes.append(f"패턴: 관찰 {left}개는 프롬프트에 담지 못해 다음 정리에서")
    questions = _counter_questions(v, plan, after)
    result = save_and_commit(ctx, "patterns", "patterns", plan)
    created, updated = result.count("create"), result.count("update")
    if not calls and not questions:
        return StepResult("ok", "새 관찰 없음", {"calls": 0, "created": 0, "updated": 0, "questions": 0})
    return StepResult("ok", f"패턴 만듦 {created} · 고침 {updated} · 반증 질문 {questions} · 거부 {len(result.errors)}",
                      {"calls": calls, "created": created, "updated": updated, "questions": questions,
                       "rejected": len(result.errors), "left": left})
