"""2b Slack 봇 (D31, D75, D76, D86). 진입점 이름(main, catch_up)은 유지한다.

보고 스레드의 답장 하나를 처리하는 순서는 봇과 루틴 3단계(catch_up)가 같다 (process_reply):
  1. 👀를 단다. 봇이면 already_reacted일 때 손을 뗀다(다른 기기의 봇이 처리 중, D86).
  2. 스레드 → 보고 날짜. 보고 스레드가 아니면 손을 뗀다.
  3. 이미 반영한 답장(state/slack/applied.jsonl)이면 ✅만 고친다.
  4. (봇) 접근 확인, 5. (봇) lock. 안 되면 👀를 떼고 남긴다 → 봇이 연결돼 있으면 다음 점검(5분) 때 다시 훑는다.
  6. lock 안에서 applied.jsonl을 다시 본다.
  7. LLM으로 해석한다(lock 안. LLM 전에 막히는지 먼저 본다, 리뷰 2). 실패하면 봇은 접고 루틴 catch_up이 받는다.
  8. 항목마다 제외·되돌리기 → applied.jsonl 한 줄.
  9. ✅를 달고 👀를 뗀다. 10. 스레드에 되짚는 답.
끊긴 뒤 다시 처리해도 같은 결과다: 항목마다 "이미 된 상태"를 보고(sb.exclude), applied.jsonl과 ✅가 남은 단계를 고른다.

루틴(catch_up 포함)은 표준 라이브러리만 쓴다. slack_sdk는 상주 봇의 Socket Mode 연결 함수 안에서만 import한다(D89).
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from datetime import date as _date
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from sb.config import LOG_DIR, SB_HOME, Config
from sb.exclude import Plan, exclude_item, interpret, undo_item
from sb.fsio import append_jsonl
from sb.llm import LlmError
from sb.lock import Lock, LockBusy
from sb.link import (CHECK, EYES, REPLY_SUBTYPES, ClaimBusy, Link, Reply, SlackLink,  # noqa: F401
                     pending_replies, user_reply)
from sb.messenger import MessengerError
from sb.messenger.slack import SlackError, SlackMessenger
from sb.notes import NoteStore
from sb.report import Report, find_by_message_ref, reports_dir
from sb.routine import RunContext, StepResult
from sb.state import StateError, new_run_id, read_json, state_dir

CATCH_UP_DAYS = 14
APPLIED_STATES = ("applied", "repaired")
# 봇의 5분 재시도 규칙 (리뷰 2): LLM을 부르기 전에 막힌 것과 일시적 Slack 오류만 다시 한다.
# LLM 실패와 다시 해도 같은 오류는 봇이 다시 하지 않고(PARK) 루틴의 하루 한 번 catch_up에 맡긴다.
# skipped-other(다른 봇이 처리 중·보고 스레드 아님)는 어느 쪽도 아니다.
RETRY_STATES = ("skipped-access", "skipped-busy", "messenger-transient")
PARK_STATES = ("llm-failed", "messenger-error")  # 작업 예외도 봇이 접는다(Bot._do)


def _now() -> datetime:
    return datetime.now().astimezone()


# ---- state/messenger/applied.jsonl (옛 경로 state/slack/applied.jsonl도 읽는다, 설계 6.6) ----

def applied_path(cfg: Config) -> Path:
    return state_dir(cfg) / "messenger" / "applied.jsonl"


def _old_applied_path(cfg: Config) -> Path:
    return state_dir(cfg) / "slack" / "applied.jsonl"


def applied_rows(cfg: Config) -> List[dict]:
    text = ""
    for path in (_old_applied_path(cfg), applied_path(cfg)):
        try:
            text += path.read_text(encoding="utf-8") + "\n"
        except FileNotFoundError:
            continue
    out = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("reply_ts"):
            out.append(row)
    return out


def _applied_row(cfg: Config, reply_ts: str) -> Optional[dict]:
    for row in applied_rows(cfg):
        if row.get("reply_ts") == reply_ts:
            return row
    return None


def thread_history(cfg: Config, thread_ts: str) -> List[dict]:
    return [r for r in applied_rows(cfg) if r.get("thread_ts") == thread_ts]


# ---- 답장 하나 ----

@dataclass
class Env:
    """process_reply가 쓰는 것. 봇과 루틴의 차이는 access_ok·acquire(봇)와 store·lock(루틴)뿐이다."""
    cfg: Config
    api: object  # SlackApi 꼴 (call)
    holder: str  # "bot" | "routine"
    llm: Callable
    now: Callable[[], datetime]
    log: Callable[[str], None]
    device: str
    store: Optional[NoteStore] = None  # 루틴: ctx.store. 봇: lock 안에서 새로 scan
    report_for: Optional[Callable[[str], Report]] = None  # 날짜 → Report (루틴은 오늘이면 ctx.report)
    access_ok: Optional[Callable[[], bool]] = None  # 봇만: 반영 직전 접근 확인 (D86)
    acquire: Optional[Callable[[], Lock]] = None  # 봇만: lock.acquire(holder="bot")
    lock: Optional[Lock] = None  # 루틴: ctx.lock (항목 사이에 refresh)
    link: Optional[Link] = None  # 메신저 연결부. None이면 api로 SlackLink를 만든다


def link_of(env: Env, channel: Optional[str] = None, user: Optional[str] = None) -> Link:
    if env.link is None:
        env.link = SlackLink(env.api, user, env.log, channel)
    elif isinstance(env.link, SlackLink):
        env.link.channel = channel or env.link.channel
        env.link.user = user or env.link.user
    return env.link


def tag(key: str) -> str:
    """로그용 메시지 이름. Works 키(W:<초>:<방>:<번호>)는 방 ID를 빼고 #번호만 (설계 6.2)."""
    from sb.messenger.works_msg import parse_key
    parsed = parse_key(key)
    return f"#{parsed[2]}" if parsed else str(key)


def _leave(env: Env, reply: Reply, why: str, result: str) -> str:
    """반영하지 않고 남긴다. 👀는 process_reply가 뗀다. 다음 catch_up·봇 훑기가 처리한다."""
    env.log(f"답장 {tag(reply.ts)}: {result} ({why})")
    return result


def _report(env: Env, date: str) -> Report:
    if env.report_for is not None:
        return env.report_for(date)
    return Report(env.cfg, date, None, None)


def summary_text(results: list, plan: Plan) -> str:
    groups = (("제외함", [r.text for r in results if r.kind == "excluded"]),
              ("되돌림", [r.text for r in results if r.kind == "undone"]),
              ("그대로", [r.text for r in results if r.kind == "skip"]),
              ("못 함", [r.text for r in results if r.kind == "error"] + list(plan.rejected)))
    lines = [f"{label}: {' · '.join(texts)}" for label, texts in groups if texts]
    if not lines:
        return "제외할 번호를 찾지 못함" + (f": {plan.unclear}" if plan.unclear else "")
    if plan.unclear:
        lines.append(f"알아듣지 못한 부분: {plan.unclear}")
    return "\n".join(lines)


def _apply(env: Env, reply: Reply, date: str, plan: Plan, lock: Optional[Lock]) -> dict:
    """lock 안에서: 항목마다 제외·되돌리기 → applied.jsonl 한 줄. 그 줄을 돌려준다."""
    cfg = env.cfg
    report = _report(env, date)  # lock 안에서 다시 읽는다(그사이 다른 답장이 바꿨을 수 있다)
    store = env.store
    if store is None:
        now = env.now()
        store = NoteStore(cfg.brain_root, new_run_id(cfg, now), now)
        store.scan()
    results = []
    for n, reason in plan.exclude:
        if lock is not None:
            lock.refresh(env.now())
        results.append(exclude_item(cfg, store, report, n, reason, reply_ts=reply.ts, device=env.device,
                                    now=env.now()))
    for n in plan.undo:
        if lock is not None:
            lock.refresh(env.now())
        results.append(undo_item(cfg, store, report, n, reply_ts=reply.ts, device=env.device, now=env.now()))
    row = {"v": 1, "reply_ts": reply.ts, "thread_ts": reply.thread_ts, "channel": reply.channel, "date": date,
           "holder": env.holder, "device": env.device, "at": env.now().isoformat(),
           "excluded": [r.n for r in results if r.kind == "excluded"],
           "undone": [r.n for r in results if r.kind == "undone"],
           "errors": [r.text for r in results if r.kind == "error"] + list(plan.rejected),
           "summary": summary_text(results, plan)}
    append_jsonl(applied_path(cfg), row)
    env.log(f"답장 {tag(reply.ts)}: 반영 (보고 {date}, 제외 {row['excluded']}, 되돌림 {row['undone']},"
            f" 못 함 {len(row['errors'])}개)")
    return row


def _finish(env: Env, reply: Reply, row: dict, repaired: bool = False) -> None:
    """완료 표시와 되짚는 답(연결부). 이미 완료 표시가 있으면 답을 다시 하지 않는다."""
    link_of(env).finish(reply, str(row.get("summary") or "반영함"), repaired=repaired)


def process_reply(env: Env, reply: Reply) -> str:
    """결과: applied, repaired, skipped-other, skipped-access, skipped-busy, llm-failed.
    👀는 이 시도의 표시다: ✅로 끝나지 않은 시도는 예외로 끝나더라도 이 시도가 단 👀만 떼고 나간다(리뷰 1-3,
    리뷰 2-4). 그래야 다음 훑기가 다른 봇이 처리 중인 것(already_reacted)으로 오해하지 않는다. 남(죽은 봇)이 단
    👀는 떼지 않고, 루틴 catch_up이 반영해 ✅를 달 때 정리한다(루틴은 👀를 보지 않는다).
    예외(MessengerError·OSError 등)는 그대로 낸다.
    연결부가 late(Works)면 처음에는 표시를 달지 않고 _attempt가 LLM 직전에 단다(설계 6.6). 그 표시는 뗄 수 없다."""
    link = link_of(env)
    if link.claim_when == "late":
        return _attempt(env, reply)
    mine = link.claim(reply)  # 이 시도가 👀를 달았는가
    if not mine and env.holder == "bot":
        env.log(f"답장 {tag(reply.ts)}: skipped-other (다른 봇이 처리 중)")
        return "skipped-other"
    try:
        result = _attempt(env, reply)
    except Exception:
        if mine:
            link.unclaim(reply)
        raise
    if result not in APPLIED_STATES and mine:
        link.unclaim(reply)  # 남(죽은 봇)이 단 👀는 떼지 않는다 (리뷰 2-4). ✅로 끝나면 finish가 뗀다
    return result


def _attempt(env: Env, reply: Reply) -> str:
    """👀를 단 뒤의 한 번. applied·repaired면 ✅까지 달고 👀를 뗐다.
    LLM(interpret)은 막힐 수 있는 것(접근, lock)을 모두 지난 뒤 lock 안에서 부른다(리뷰 2-3): skipped-access·
    skipped-busy는 LLM을 부르지 않은 채 끝나므로 5분마다 다시 해도 LLM 비용이 없다. lock을 LLM 동안 쥐는 것은
    루틴 catch_up과 같다(봇 lock TTL 300초 > LLM 시간 제한 180초, 반영 전에 refresh)."""
    cfg = env.cfg
    date = find_by_message_ref(cfg, reply.thread_ts)
    if date is None:
        return _leave(env, reply, "보고 스레드가 아님", "skipped-other")
    row = _applied_row(cfg, reply.ts)
    if row is not None:
        _finish(env, reply, row, repaired=True)
        return "repaired"
    if env.access_ok is not None and not env.access_ok():
        return _leave(env, reply, "드라이브 접근 확인 전", "skipped-access")
    lock = env.lock
    owned = None
    if env.acquire is not None:
        try:
            owned = lock = env.acquire()
        except LockBusy as e:
            return _leave(env, reply, str(e), "skipped-busy")
    try:
        row = _applied_row(cfg, reply.ts)  # lock 안에서 다시 본다
        result = "repaired" if row is not None else "applied"
        if row is None:
            if link_of(env).claim_when == "late":
                try:
                    if not link_of(env).claim(reply):
                        return _leave(env, reply, "이미 완료 표시가 있음", "skipped-other")
                except ClaimBusy:
                    return _leave(env, reply, "다른 기기가 처리 중", "skipped-busy")
            try:
                plan = interpret(env.llm, _report(env, date), reply.text, thread_history(cfg, reply.thread_ts))
            except LlmError as e:
                return _leave(env, reply, f"해석 실패: {e}", "llm-failed")
            row = _apply(env, reply, date, plan, lock)
    finally:
        if owned is not None:
            owned.release()
    _finish(env, reply, row, repaired=result == "repaired")
    return result


# ---- 스레드 훑기 (루틴 catch_up과 봇 연결 때) ----

def recent_report_refs(cfg: Config, today: str, days: int = CATCH_UP_DAYS) -> List[Tuple[str, str]]:
    """(날짜, 보고 메시지 ts). 오늘부터 days일 전까지의 보고. 파일 ref(file:…)는 뺀다."""
    folder = reports_dir(cfg)
    if not folder.is_dir():
        return []
    oldest = _date.fromisoformat(today) - timedelta(days=days)
    out = []
    for path in sorted(folder.glob("*.json")):
        try:
            if _date.fromisoformat(path.stem) < oldest:
                continue
            data = read_json(path) or {}
        except (ValueError, StateError, OSError):
            continue
        for ref in data.get("message_refs") or []:
            ref = str(ref)
            if ref and not ref.startswith("file:"):
                out.append((path.stem, ref))
    return out


def try_reply(env: Env, reply: Reply) -> str:
    """process_reply의 결과, 또는 메신저 오류면 messenger-transient/messenger-error."""
    try:
        return process_reply(env, reply)
    except MessengerError as e:
        env.log(f"답장 {tag(reply.ts)}: 메신저 오류: {e}")
        return "messenger-transient" if getattr(e, "transient", False) else "messenger-error"


def park_key(reply: Reply) -> Tuple[str, str]:
    """봇이 다시 하지 않을 답장의 열쇠. 글이 바뀌면(고친 답장) 다른 열쇠다."""
    return (reply.ts, reply.text)


def sweep(env: Env, channel: str, user: str, today: str, days: int = CATCH_UP_DAYS,
          parked: Optional[set] = None) -> Tuple[int, int]:
    """최근 보고 스레드의 ✅ 없는 답장을 차례로 처리한다. (반영한 수, 미룬 수).
    미룬 수는 5분 재시도 대상(RETRY_STATES)과 일시적 오류로 읽지 못한 스레드다. 0이 아니면 봇은 다음 점검 때
    다시 훑는다. parked(봇만)를 주면 그 안의 답장은 건너뛰고, PARK_STATES로 끝난 답장을 넣는다.
    한 스레드의 메신저 오류는 그 스레드만 건너뛴다."""
    link = link_of(env, channel, user)
    begin = getattr(link, "begin_sweep", None)
    if callable(begin):
        begin()
    done = deferred = 0
    for date, ref in recent_report_refs(env.cfg, today, days):
        try:
            replies = link.pending(ref)
        except MessengerError as e:
            env.log(f"보고 {date} 스레드를 읽지 못함: {e}")
            if getattr(e, "transient", False):
                deferred += 1
            continue
        for reply in replies:
            if parked is not None and park_key(reply) in parked:
                continue
            result = try_reply(env, reply)
            if result in APPLIED_STATES:
                done += 1
            elif result in RETRY_STATES:
                deferred += 1
            elif result in PARK_STATES and parked is not None:
                parked.add(park_key(reply))
    return done, deferred


def catch_up(ctx: RunContext) -> StepResult:
    """루틴 단계 3: 보고 스레드를 다시 읽어 완료 표시 없는 답장만 처리한다 (D31, D86). 루틴 lock 안에서 돈다.
    Works면 질문 스레드의 번호 답도 처리한다(설계 6.7). 남은 질문은 루틴 끝(_send_questions)에서 다시 묻는다."""
    from sb.messenger.works_link import WorksLink, link_for
    messenger = ctx.messenger
    link = link_for(messenger, ctx.cfg, log=ctx.log)
    if link is None:
        return StepResult("skipped", "답장을 받는 메신저(Slack·Works)가 아님")
    env = Env(cfg=ctx.cfg, api=getattr(messenger, "api", None), holder="routine", llm=ctx.llm, now=_now,
              log=ctx.log, device=ctx.cfg.device, store=ctx.store, lock=ctx.lock, link=link,
              report_for=lambda d: ctx.report if d == ctx.today else Report(ctx.cfg, d, None, None))
    try:
        channel = messenger.channel()  # type: ignore[attr-defined]
        done, deferred = sweep(env, channel, messenger.user, ctx.today)  # type: ignore[attr-defined]
    except MessengerError as e:  # 보내기 실패와 같은 원칙: 단계를 실패시키지 않는다
        ctx.log(f"메신저 응답 점검을 하지 못함: {e}")
        code = getattr(e, "error", None) or getattr(e, "kind", None) or type(e).__name__
        return StepResult("ok", f"메신저 오류: {code}", {"applied": 0, "deferred": 0})
    counts = {"applied": done, "deferred": deferred}
    text = f"답장 {done}개 반영, {deferred}개 미룸"
    if isinstance(link, WorksLink):
        answered, later = sweep_questions(env, link)
        counts["answered"] = answered
        counts["deferred"] += later
        text += f", 질문 답 {answered}개"
    return StepResult("ok", text, counts)


# ---- 질문 번호 답 (Works, 설계 6.7) ----

def parse_choice(text: str, options) -> Optional[str]:
    """답 글 → 선택지 value. 1..n 번호 또는 선택지 이름과 똑같은 글. 아니면 None. LLM을 쓰지 않는다."""
    t = str(text or "").strip()
    opts = list(options or [])
    if t.isdigit():
        n = int(t)
        return opts[n - 1][0] if 1 <= n <= len(opts) else None
    for value, label in opts:
        if t == label:
            return value
    return None


_RO = {1: "로", 2: "로", 3: "으로", 4: "로", 5: "로", 6: "으로", 7: "로", 8: "로", 9: "로", 0: "으로"}


def _choice_hint(n: int) -> str:
    nums = [str(i) for i in range(1, n + 1)]
    if n <= 1:
        return "1로 답해 주세요"
    head = ", ".join(nums[:-1])
    return f"{head} 또는 {nums[-1]}{_RO[n % 10]} 답해 주세요"


def handle_answer(env: Env, reply: Reply) -> str:
    """질문 스레드의 번호 답: 질문 찾기 → 접근 → lock → open인가 → 번호 → 처리 표시 → dispatch_answer → 결과 글.
    결과: answered, unclear, already, ignored, skipped-access, skipped-busy, skipped-other, failed.
    접근·lock으로 막히면 글을 달지 않는다(완료 줄이 생기면 다시 시도하지 않으므로). 다음 훑기가 다시 한다."""
    from sb.messenger import dispatch_answer, find_question_by_ref, open_questions
    link = link_of(env)
    q = find_question_by_ref(env.cfg, reply.thread_ts)
    if q is None:
        return "ignored"
    if env.access_ok is not None and not env.access_ok():
        env.log(f"질문 답 {q.qid}: skipped-access")
        return "skipped-access"
    owned = None
    if env.acquire is not None:
        try:
            owned = env.acquire()
        except LockBusy:
            env.log(f"질문 답 {q.qid}: skipped-busy")
            return "skipped-busy"
    try:
        is_done = getattr(link, "is_done", None)
        if q.qid not in {o.qid for o in open_questions(env.cfg, on_error=env.log)}:
            if callable(is_done) and is_done(reply):  # 이 답은 이미 처리했다(큐에 한 번 더 있었음): 글을 달지 않는다
                return "already"
            link.notice(reply, "이미 처리됨")
            return "already"
        value = parse_choice(reply.text, q.options)
        if value is None:
            if callable(is_done) and is_done(reply):
                return "unclear"
            link.notice(reply, _choice_hint(len(q.options)))
            return "unclear"
        if link.claim_when == "late":
            try:
                if not link.claim(reply):
                    return "already"
            except ClaimBusy:
                env.log(f"질문 답 {q.qid}: skipped-busy (다른 기기가 처리 중)")
                return "skipped-busy"
        try:
            text = dispatch_answer(env.cfg, q.qid, value, by=reply.user, now=env.now())
        except Exception as e:  # 처리기 실패: dispatch_answer가 질문을 open으로 되돌렸다
            env.log(f"질문 답 {q.qid}: failed ({type(e).__name__}: {e})")
            link.notice(reply, f"처리하지 못함: {type(e).__name__}: {e}. 다시 답해 주세요")
            return "failed"
    finally:
        if owned is not None:
            owned.release()
    if text == "이미 처리됨":
        link.notice(reply, text)
        return "already"
    label = dict(q.options).get(value, value)
    link.finish(reply, f"→ {label} ({text})", repaired=False)
    env.log(f"질문 답 {q.qid}: answered ({value})")
    return "answered"


def try_answer(env: Env, reply: Reply) -> str:
    try:
        return handle_answer(env, reply)
    except MessengerError as e:
        env.log(f"질문 답 {tag(reply.ts)}: 메신저 오류: {e}")
        return "messenger-transient" if getattr(e, "transient", False) else "messenger-error"


def sweep_questions(env: Env, link) -> Tuple[int, int]:
    """open 질문마다 완료 줄 없는 답을 차례로 본다. 반영되거나 막히면 그 질문은 거기서 멈춘다. (답한 수, 미룬 수)."""
    from sb.messenger import open_questions
    answered = deferred = 0
    for q in open_questions(env.cfg, on_error=env.log):
        try:
            replies = link.question_pending(q)
        except MessengerError as e:
            env.log(f"질문 {q.qid} 스레드를 읽지 못함: {e}")
            if getattr(e, "transient", False):
                deferred += 1
            continue
        for reply in replies:
            result = try_answer(env, reply)
            if result == "answered":
                answered += 1
                break
            if result in RETRY_STATES:
                deferred += 1
                break
            if result not in ("unclear", "already"):
                break
    return answered, deferred


# ---- 버튼 답 ----

def _notice(env: Env, channel: str, thread_ts: str, text: str) -> None:
    link_of(env).notice(Reply(channel, thread_ts, thread_ts, "", ""), text)


def handle_action(env: Env, payload: dict, user: str) -> str:
    """버튼 답 (D40, D19, D81): 접근 확인 → lock → dispatch_answer → 질문 메시지를 답으로 바꿈(버튼 없앰).
    결과: answered, ignored, skipped-access, skipped-busy, failed.
    겹침은 dispatch_answer의 mark_answered가 막는다. 연결된 봇이 없을 때 누른 버튼은 Slack이 사용자에게 오류를
    보여 주고, 질문은 open으로 남아 다음 루틴이 다시 보낸다(설계 12)."""
    from sb.messenger import dispatch_answer, load_question
    from sb.messenger.slack import parse_action
    parsed = parse_action(payload)
    if parsed is None or (payload.get("user") or {}).get("id") != user:
        return "ignored"
    qid, value = parsed
    container = payload.get("container") or {}
    message = payload.get("message") or {}
    channel = str(container.get("channel_id") or (payload.get("channel") or {}).get("id") or "")
    msg_ts = str(container.get("message_ts") or message.get("ts") or "")
    thread_ts = str(message.get("thread_ts") or msg_ts)
    if env.access_ok is not None and not env.access_ok():
        _notice(env, channel, thread_ts, "지금은 반영할 수 없음(드라이브 접근 확인 전). 잠시 뒤 다시 눌러 주세요")
        env.log(f"버튼 {qid}: skipped-access")
        return "skipped-access"
    owned = None
    if env.acquire is not None:
        try:
            owned = env.acquire()
        except LockBusy:
            _notice(env, channel, thread_ts, "다른 기기가 정리 중이라 반영하지 못함. 잠시 뒤 다시 눌러 주세요")
            env.log(f"버튼 {qid}: skipped-busy")
            return "skipped-busy"
    try:
        q = load_question(env.cfg, qid)
        text = dispatch_answer(env.cfg, qid, value, by=user, now=env.now())
    except Exception as e:  # 처리기 실패: dispatch_answer가 질문을 open으로 되돌렸다
        env.log(f"버튼 {qid}: failed ({type(e).__name__}: {e})")
        _notice(env, channel, thread_ts, f"처리하지 못함: {type(e).__name__}: {e}. 다시 눌러 주세요")
        return "failed"
    finally:
        if owned is not None:
            owned.release()
    label = dict(q.options).get(value, value) if q is not None else value
    question_text = q.text if q is not None else str(message.get("text") or "")
    # 이미 답한 질문이면 지금 누른 답을 적지 않는다(앞 답이 반영됐다)
    new_text = f"{question_text}\n→ {text}" if text == "이미 처리됨" else f"{question_text}\n→ {label} ({text})"
    env.api.call("chat.update", channel=channel, ts=msg_ts, text=new_text,  # type: ignore[attr-defined]
                 blocks=[{"type": "section", "text": {"type": "mrkdwn", "text": new_text}}])
    env.log(f"버튼 {qid}: answered ({value})")
    return "answered"


# ---- 상주 봇 (sb bot run) ----

CHECK_INTERVAL = 300  # 점검 주기 (Stop hook 깨우기 간격과 같음, 결정 Q2)
ACCESS_WINDOW = 7200  # 마지막 접근 ok 뒤 이 시간까지 접근된다고 본다 (결정 Q2)
ACCESS_KEY = "bot-access-ok"  # 로컬 표시: 마지막으로 ok를 받은 probe의 ts


def reply_from_event(event: dict, channel: str, user: str) -> Optional[Reply]:
    """Socket Mode events_api의 event에서 처리할 답장만 고른다(설정 채널, 판정은 user_reply)."""
    if not isinstance(event, dict) or event.get("type") != "message" or event.get("channel") != channel:
        return None
    return user_reply(event, channel, user)


def connect_socket(app_token: str, on_request: Callable, log: Callable[[str], None]):
    """Socket Mode로 연결한다. slack_sdk(pydeps)는 여기서만 import한다(D88, D89). 없으면 ImportError."""
    from slack_sdk.socket_mode import SocketModeClient  # noqa: WPS433 (pydeps)
    client = SocketModeClient(app_token=app_token)
    client.socket_mode_request_listeners.append(on_request)
    client.connect()
    log("Slack에 연결함 (Socket Mode)")
    return client


def _sdk_ack(client, envelope_id: str) -> None:
    from slack_sdk.socket_mode.response import SocketModeResponse  # noqa: WPS433 (pydeps)
    client.send_socket_mode_response(SocketModeResponse(envelope_id=envelope_id))


def _sdk_close(client) -> None:
    client.close()


def make_bot_logger(log_dir: Path) -> Callable[[str], None]:
    """~/.second-brain/logs/bot-<날짜>.log. 답장 글과 토큰은 넣지 않는다(D49)."""
    def log(msg: str) -> None:
        now = _now()
        try:
            Path(log_dir).mkdir(parents=True, exist_ok=True)
            with open(Path(log_dir) / f"bot-{now.date().isoformat()}.log", "a", encoding="utf-8") as f:
                for line in str(msg).splitlines() or [""]:
                    f.write(f"{now.isoformat(timespec='seconds')} {line}\n")
        except OSError:
            pass
    return log


class Bot:
    """5분마다 probe를 쓰고 접근을 판정해, 마지막 ok 뒤 ACCESS_WINDOW 안이면 Socket Mode로 연결한다(D86, D87).
    받은 요청은 바로 ack하고, 처리는 작업 스레드 하나가 차례로 한다(저장소 쓰기는 한 번에 하나)."""

    def __init__(self, cfg: Config, messenger: SlackMessenger, app_token: str, *, connect: Callable = connect_socket,
                 close: Callable = _sdk_close, ack: Callable = _sdk_ack, access: Optional[Callable] = None,
                 write_probe: Optional[Callable] = None, llm: Optional[Callable] = None,
                 clock: Callable[[], datetime] = _now, sleep: Callable[[float], None] = None,  # type: ignore[assignment]
                 sb_home: Optional[Path] = None, log: Optional[Callable[[str], None]] = None,
                 probe_budget: Optional[float] = None):
        import queue
        import time

        from sb import drive
        from sb.config import SB_HOME
        from sb.launchd import PROBE_BUDGET
        self.cfg = cfg
        self.messenger = messenger
        self._app_token = app_token
        self._connect, self._close, self._ack = connect, close, ack
        self._access = access or drive.check_access
        self._write_probe = write_probe or drive.write_probe
        self._clock = clock
        self._sleep = sleep or time.sleep
        self._sb_home = Path(sb_home) if sb_home is not None else SB_HOME
        self.log = log or make_bot_logger(LOG_DIR)
        self._probe_budget = PROBE_BUDGET if probe_budget is None else probe_budget
        self._llm = llm or self._run_llm
        self._queue: "queue.Queue" = queue.Queue()
        self.client = None
        self.retry = False  # 미룬 답장이 있음 → 연결돼 있으면 다음 tick에 훑는다 (리뷰 1-4)
        self.parked: set = set()  # 봇이 다시 하지 않을 답장(park_key). 루틴 catch_up이 받는다 (리뷰 2)
        self.channel = messenger.channel()
        self.user = messenger.user

    def _run_llm(self, prompt: str, schema: dict, *, model: str, max_turns: int, timeout: float):
        from sb import llm
        return llm.run_json(prompt, schema, brain_root=self.cfg.brain_root, model=model, max_turns=max_turns,
                            timeout=timeout, log=self.log)

    # ---- 접근 ----

    def _check(self, now: datetime) -> None:
        """check_access를 부르고 ok면 그 probe의 ts를 로컬에 적는다. 오류는 로그만."""
        from sb.state import local_get, local_set
        try:
            acc = self._access(self.cfg, now, self._sb_home)
        except Exception as e:
            self.log(f"접근 판정 오류: {type(e).__name__}: {e}")
            return
        if acc.ok:
            judged = local_get(self.cfg, "probe-judged", self._sb_home)
            try:
                ts = datetime.fromisoformat(judged).isoformat() if judged else now.isoformat()
            except ValueError:
                ts = now.isoformat()
            try:
                local_set(self.cfg, ACCESS_KEY, ts, self._sb_home)
            except OSError as e:
                self.log(f"접근 표시를 쓰지 못함: {e}")

    def accessible(self, now: datetime) -> bool:
        from sb.state import local_get
        value = local_get(self.cfg, ACCESS_KEY, self._sb_home)
        if not value:
            return False
        try:
            return (now - datetime.fromisoformat(value)).total_seconds() <= ACCESS_WINDOW
        except (ValueError, TypeError):
            return False

    def recheck(self) -> bool:
        """반영 직전 접근 확인(D86): 한 번 더 판정한 뒤 창으로 본다."""
        now = self._clock()
        self._check(now)
        return self.accessible(now)

    def env(self) -> Env:
        from sb.lock import BOT_TTL, acquire
        return Env(cfg=self.cfg, api=self.messenger.api, holder="bot", llm=self._llm, now=self._clock, log=self.log,
                   device=self.cfg.device, access_ok=self.recheck,
                   acquire=lambda: acquire(self.cfg, "bot", BOT_TTL, self._clock(), sleep=self._sleep,
                                           sb_home=self._sb_home))

    # ---- 점검 한 번 ----

    def _probe(self, now: datetime) -> None:
        """probe를 쓰고(시간 제한 안에서) 접근을 판정한다."""
        from sb.session_start import call_within
        try:
            finished, _ = call_within(lambda: self._write_probe(self.cfg, now, self._sb_home), self._probe_budget,
                                      name="sb-bot-probe")
            if not finished:
                self.log(f"probe를 {self._probe_budget:g}초 안에 쓰지 못함 (클라우드 드라이브가 멈췄을 수 있음)")
        except Exception as e:
            self.log(f"probe를 쓰지 못함: {type(e).__name__}: {e}")
        self._check(now)

    def tick(self) -> None:
        now = self._clock()
        self._probe(now)
        ok = self.accessible(now)
        if ok and self.client is None:
            try:
                self.client = self._connect(self._app_token, self.on_request, self.log)
            except ImportError:
                raise
            except Exception as e:
                self.log(f"Slack에 연결하지 못함: {type(e).__name__}: {e}")
                return
            self._sweep_later()  # 연결할 때 밀린 답장을 한 번 훑는다 (결정 Q3)
        elif ok and self.retry:
            self._sweep_later()  # 연결돼 있는 동안 미룬 답장은 CHECK_INTERVAL 안에 다시 시도한다
        elif not ok and self.client is not None:
            client, self.client = self.client, None
            try:
                self._close(client)
            except Exception as e:
                self.log(f"연결을 닫지 못함: {type(e).__name__}: {e}")
            self.log("드라이브 접근이 확인되지 않아 Slack 연결을 끊음")

    # ---- 요청과 작업 ----

    def on_request(self, client, req) -> None:
        """먼저 ack하고(LLM이 길어도 Slack이 다시 보내지 않게), 처리할 것만 큐에 넣는다."""
        try:
            self._ack(client, req.envelope_id)
        except Exception as e:
            self.log(f"ack하지 못함: {type(e).__name__}: {e}")
        payload = req.payload or {}
        if req.type == "events_api":
            reply = reply_from_event(payload.get("event") or {}, self.channel, self.user)
            if reply is not None:
                self.enqueue(("reply", reply))
        elif req.type == "interactive" and payload.get("type") == "block_actions":
            self.enqueue(("action", payload))

    def enqueue(self, job: tuple) -> None:
        self._queue.put(job)

    def _sweep_later(self) -> None:
        self.retry = False  # 훑기 결과가 다시 정한다
        if ("sweep", None) not in self.pending():
            self.enqueue(("sweep", None))

    def pending(self) -> List[tuple]:
        return list(self._queue.queue)

    def _do(self, job: tuple) -> None:
        kind, arg = job
        try:
            if kind == "reply":
                if park_key(arg) in self.parked:
                    return
                result = try_reply(self.env(), arg)
                if result in RETRY_STATES:
                    self.retry = True
                elif result in PARK_STATES:
                    self.parked.add(park_key(arg))
            elif kind == "action":
                handle_action(self.env(), arg, self.user)
            elif kind == "sweep":
                done, deferred = sweep(self.env(), self.channel, self.user, self._clock().date().isoformat(),
                                       parked=self.parked)
                self.log(f"훑기: 답장 {done}개 반영, {deferred}개 미룸")
                if deferred:
                    self.retry = True
        except Exception as e:  # 작업 하나의 실패로 봇이 멈추지 않는다. 다시 하지 않고 루틴 catch_up에 맡긴다
            self.log(f"작업 실패 ({kind}): {type(e).__name__}: {e}")
            if kind == "reply":
                self.parked.add(park_key(arg))

    def drain(self) -> None:
        """큐에 있는 작업을 지금 스레드에서 차례로 한다 (테스트용)."""
        import queue
        while True:
            try:
                job = self._queue.get_nowait()
            except queue.Empty:
                return
            self._do(job)

    def _worker(self) -> None:
        while True:
            self._do(self._queue.get())

    def run_forever(self) -> None:
        import threading
        threading.Thread(target=self._worker, name="sb-bot-worker", daemon=True).start()
        while True:
            self.tick()
            self._sleep(CHECK_INTERVAL)


# ---- Works 상주 봇 (설계 6.5) ----

POLL_INTERVAL = 30  # Works 한 바퀴 주기 (사용자 결정: 30초 고정)


class WorksBot(Bot):
    """30초마다 한 바퀴 읽고, CHECK_INTERVAL마다 probe를 쓴다. 접근 창 안에서만 읽는다(Slack 봇의 연결과 같은 자리).
    접근 창에 처음 들어오면 최근 보고·질문 스레드를 한 번 훑는다(밀린 답장)."""

    def __init__(self, cfg: Config, messenger, *, poller=None, link=None, **kw):
        from sb.messenger.works_link import WorksLink, WorksPoller
        super().__init__(cfg, messenger, "", **kw)
        self.link = link or WorksLink(messenger, cfg, device=cfg.device, log=self.log)
        self.poller = poller or WorksPoller(self.link, cfg)
        self.active = False
        self._last_probe: Optional[datetime] = None

    def env(self) -> Env:
        e = super().env()
        e.api = None
        e.link = self.link
        return e

    def tick(self) -> None:
        now = self._clock()
        probed = self._last_probe is None or (now - self._last_probe).total_seconds() >= CHECK_INTERVAL
        if probed:
            self._last_probe = now
            self._probe(now)
        if not self.accessible(now):
            if self.active:
                self.log("드라이브 접근이 확인되지 않아 Works 확인을 멈춤")
            self.active = False
            return
        if not self.active:
            self.active = True
            self.log("Works 확인을 시작함 (30초마다)")
            self._sweep_later()
        elif probed and self.retry:
            self._sweep_later()
        try:
            jobs = self.poller.round(now.date().isoformat())
        except Exception as e:  # 한 바퀴의 실패로 봇이 멈추지 않는다
            self.log(f"폴링 실패: {type(e).__name__}: {e}")
            return
        for kind, reply in jobs:
            self.enqueue(("reply" if kind == "reply" else "answer", reply))

    def _do(self, job: tuple) -> None:
        kind, arg = job
        if kind not in ("answer", "sweep"):
            return super()._do(job)
        try:
            if kind == "answer":
                if try_answer(self.env(), arg) in RETRY_STATES:
                    self.retry = True
                return
            env = self.env()
            done, deferred = sweep(env, self.channel, self.user, self._clock().date().isoformat(),
                                   parked=self.parked)
            answered, later = sweep_questions(env, self.link)
            self.log(f"훑기: 답장 {done}개 반영, {deferred}개 미룸, 질문 답 {answered}개")
            if deferred or later:
                self.retry = True
        except Exception as e:
            self.log(f"작업 실패 ({kind}): {type(e).__name__}: {e}")

    def run_forever(self) -> None:
        import threading
        threading.Thread(target=self._worker, name="sb-bot-worker", daemon=True).start()
        while True:
            self.tick()
            self._sleep(POLL_INTERVAL)


def _run_works(cfg: Config, log: Callable[[str], None]) -> int:
    from sb.messenger import works as wmod
    from sb.messenger.works_api import WorksError, record_fault, works_service
    try:
        wmod.read_token(works_service(cfg.purpose))  # 토큰이 없으면 고칠 때까지 다시 뜨지 않는다
        messenger = wmod.WorksMessenger(cfg, sb_home=SB_HOME, log=log)
    except MessengerError as e:
        log(f"Works 설정이 덜 돼 끝남: {e}")
        if isinstance(e, WorksError):
            record_fault(cfg, e, _now(), SB_HOME)
        sys.stderr.write(f"sb bot: {e}\n")
        return 0
    try:
        log(f"시작: {cfg.purpose}/{cfg.device} (Works)")
        WorksBot(cfg, messenger, log=log, sb_home=SB_HOME).run_forever()
    except Exception as e:
        log(f"봇이 멈춤: {type(e).__name__}: {e}")
        return 1
    return 1


def _config_path() -> Path:
    import os

    from sb.config import DEFAULT_CONFIG_PATH
    return Path(os.environ["SB_CONFIG"]) if os.environ.get("SB_CONFIG") else DEFAULT_CONFIG_PATH


def main(args: List[str]) -> int:
    """sb bot run|doctor. launchd 상주(KeepAlive SuccessfulExit=false): 0으로 끝나면 다시 뜨지 않는다.
    설정·토큰이 없으면 0(고친 뒤 sb install을 다시 돌리면 뜬다), 그 밖의 오류(pydeps 없음 포함)는 1(launchd가 다시 띄움)."""
    from sb.config import ConfigError, load_config
    from sb.messenger.slack import app_service, read_token
    if not args or args[0] not in ("run", "doctor"):
        sys.stderr.write("사용법: sb bot run|doctor\n")
        return 2
    log = make_bot_logger(LOG_DIR)
    try:
        cfg = load_config(_config_path())
    except ConfigError as e:
        log(f"설정을 읽지 못해 끝남: {e}")
        sys.stderr.write(f"sb bot: {e}\n")
        return 0
    if args[0] == "doctor":
        if isinstance(cfg.messenger, dict) and cfg.messenger.get("type") == "works":
            from sb import works_cli
            lines = works_cli.doctor(cfg)
        else:
            lines = doctor(cfg)
        sys.stdout.write("\n".join(lines) + "\n")
        return 0 if all(line.startswith("OK") for line in lines) else 1
    kind = cfg.messenger.get("type") if isinstance(cfg.messenger, dict) else None
    if kind == "works":
        return _run_works(cfg, log)
    if kind != "slack":
        log("메신저가 Slack·Works가 아니라 끝남 (config.json의 messenger)")
        return 0
    try:
        messenger = SlackMessenger(cfg)
        app_token = read_token(app_service(cfg.purpose))
    except MessengerError as e:  # 토큰 없음·user 없음: 사용자가 고칠 때까지 다시 뜨지 않는다
        log(f"Slack 설정이 덜 돼 끝남: {e}")
        sys.stderr.write(f"sb bot: {e}\n")
        return 0
    try:
        log(f"시작: {cfg.purpose}/{cfg.device}")
        Bot(cfg, messenger, app_token, log=log).run_forever()
    except ImportError as e:
        log(f"slack_sdk를 불러오지 못함 (scripts/install-app.sh로 pydeps를 다시 설치): {e}")
        return 1
    except Exception as e:
        log(f"봇이 멈춤: {type(e).__name__}: {e}")
        return 1
    return 1  # pragma: no cover - run_forever는 돌아오지 않는다


# ---- sb bot doctor ----

SDK_VERSION = "3.48.0"  # requirements-bot.txt
BASE_SCOPES = {"chat:write", "files:write", "reactions:read", "reactions:write"}


def required_scopes(channel: Optional[str]) -> set:
    """보낼 곳에 따라 필요한 bot scope. DM(channel 없음)은 im:*, 공개 채널 C…는 channels:history,
    비공개 채널 G…는 groups:history."""
    if not channel:
        return BASE_SCOPES | {"im:history", "im:write"}
    return BASE_SCOPES | {"groups:history" if channel.startswith("G") else "channels:history"}


def _sdk_version() -> Optional[str]:
    try:
        from slack_sdk.version import __version__  # noqa: WPS433 (pydeps)
    except ImportError:
        return None
    return str(__version__)


def doctor(cfg: Config, *, token_reader: Optional[Callable] = None, api_factory: Optional[Callable] = None,
           is_loaded: Optional[Callable] = None, sdk_version: Callable[[], Optional[str]] = _sdk_version,
           sb_home: Optional[Path] = None, now: Callable[[], datetime] = _now) -> List[str]:
    """사용자가 Slack을 준비한 뒤 확인한다. 한 줄씩 "OK …"/"FAIL …". 토큰 값은 찍지 않는다."""
    from sb import launchd
    from sb.config import SB_HOME
    from sb.messenger.slack import SlackApi, app_service, bot_service, read_token
    from sb.state import local_get
    token_reader = token_reader or read_token
    api_factory = api_factory or SlackApi
    is_loaded = is_loaded or launchd.is_loaded
    sb_home = Path(sb_home) if sb_home is not None else SB_HOME

    def ok(good: bool, text: str) -> str:
        return f"{'OK' if good else 'FAIL'} {text}"

    conf = cfg.messenger if isinstance(cfg.messenger, dict) else {}
    if not conf:
        return [ok(False, "설정: config.json에 messenger 설정이 없음 (type slack 또는 works)")]
    if conf.get("type") != "slack":
        return [ok(False, "설정: config.json의 messenger.type이 slack이 아님")]
    lines = []
    user = conf.get("user")
    channel = conf.get("channel") or None
    lines.append(ok(bool(user), f"설정: 받는 사용자 {user}" if user else "설정: messenger.user(Slack 사용자 ID)가 없음"))
    tokens = {}
    for kind, service in (("bot", bot_service(cfg.purpose)), ("app", app_service(cfg.purpose))):
        try:
            tokens[kind] = token_reader(service)
            lines.append(ok(True, f"토큰: Keychain {service}"))
        except MessengerError as e:
            lines.append(ok(False, f"토큰: {e}"))
    if "bot" in tokens:
        api = api_factory(tokens["bot"])
        try:
            info = api.call("auth.test")
            missing = sorted(required_scopes(channel) - api.scopes())
            lines.append(ok(not missing, f"bot 토큰: 봇 사용자 {info.get('user_id')} (팀 {info.get('team')})"
                            + (f", 빠진 scope: {', '.join(missing)}" if missing else ", scope 충분")))
        except MessengerError as e:
            lines.append(ok(False, f"bot 토큰: {e}"))
        if user:
            try:
                where = SlackMessenger(cfg, api=api).channel()
                lines.append(ok(True, f"보낼 곳: {where} ({'DM' if not channel else '채널'})"))
            except MessengerError as e:
                lines.append(ok(False, f"보낼 곳: {e}"))
    if "app" in tokens:
        try:
            api_factory(tokens["app"]).call("apps.connections.open")
            lines.append(ok(True, "app 토큰: Socket Mode 연결 주소를 받음"))
        except MessengerError as e:
            lines.append(ok(False, f"app 토큰: {e}"))
    version = sdk_version()
    lines.append(ok(version == SDK_VERSION, f"slack_sdk: {version}" if version
                    else "slack_sdk: ~/.second-brain/pydeps에 없음 (scripts/install-app.sh로 다시 설치)"))
    label = launchd.bot_label(cfg.purpose)
    loaded = is_loaded(label)
    lines.append(ok(loaded, f"LaunchAgent: {label} {'올라가 있음' if loaded else '없음 (sb install을 다시 실행)'}"))
    seen = local_get(cfg, ACCESS_KEY, sb_home)
    try:
        fresh = bool(seen) and (now() - datetime.fromisoformat(seen)).total_seconds() <= ACCESS_WINDOW  # type: ignore[arg-type]
    except (ValueError, TypeError):
        fresh = False
    lines.append(ok(fresh, f"접근: 마지막 드라이브 업로드 확인 {seen or '없음'}"
                    + ("" if fresh else f" ({ACCESS_WINDOW // 3600}시간 안이 아니라 봇이 연결하지 않음)")))
    return lines
