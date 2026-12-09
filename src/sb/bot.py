"""2b Slack 봇 (D31, D75, D76, D86). 진입점 이름(main, catch_up)은 유지한다.

보고 스레드의 답장 하나를 처리하는 순서는 봇과 루틴 3단계(catch_up)가 같다 (process_reply):
  1. 👀를 단다. 봇이면 already_reacted일 때 손을 뗀다(다른 기기의 봇이 처리 중, D86).
  2. 스레드 → 보고 날짜. 보고 스레드가 아니면 손을 뗀다.
  3. 이미 반영한 답장(state/slack/applied.jsonl)이면 ✅만 고친다.
  4. LLM으로 해석한다(lock 밖. 길어도 lock을 오래 쥐지 않게).
  5. (봇) 접근 확인, 6. (봇) lock. 안 되면 👀를 떼고 남긴다 → 다음 catch_up·연결 때 훑기가 처리한다.
  7. lock 안에서 applied.jsonl을 다시 본다. 8. 항목마다 제외·되돌리기 → applied.jsonl 한 줄.
  9. ✅를 달고 👀를 뗀다. 10. 스레드에 되짚는 답.
끊긴 뒤 다시 처리해도 같은 결과다: 항목마다 "이미 된 상태"를 보고(sb.exclude), applied.jsonl과 ✅가 남은 단계를 고른다.

루틴(catch_up 포함)은 표준 라이브러리만 쓴다. slack_sdk는 상주 봇의 Socket Mode 연결 함수 안에서만 import한다(D89).
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from datetime import date as _date
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from sb.config import Config
from sb.exclude import Plan, exclude_item, interpret, undo_item
from sb.fsio import append_jsonl
from sb.llm import LlmError
from sb.lock import Lock, LockBusy
from sb.messenger.slack import SlackError, SlackMessenger
from sb.notes import NoteStore
from sb.report import Report, find_by_message_ref, reports_dir
from sb.routine import RunContext, StepResult
from sb.state import StateError, new_run_id, read_json, state_dir

EYES = "eyes"
CHECK = "white_check_mark"
CATCH_UP_DAYS = 14
APPLIED_STATES = ("applied", "repaired")


def _now() -> datetime:
    return datetime.now().astimezone()


# ---- state/slack/applied.jsonl ----

def applied_path(cfg: Config) -> Path:
    return state_dir(cfg) / "slack" / "applied.jsonl"


def applied_rows(cfg: Config) -> List[dict]:
    try:
        text = applied_path(cfg).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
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
class Reply:
    channel: str
    thread_ts: str
    ts: str
    user: str
    text: str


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


def _react(env: Env, reply: Reply, name: str) -> bool:
    """반응을 단다. 이미 달려 있으면 False."""
    try:
        env.api.call("reactions.add", channel=reply.channel, timestamp=reply.ts, name=name)  # type: ignore[attr-defined]
        return True
    except SlackError as e:
        if e.error == "already_reacted":
            return False
        raise


def _unreact(env: Env, reply: Reply, name: str) -> None:
    try:
        env.api.call("reactions.remove", channel=reply.channel, timestamp=reply.ts, name=name)  # type: ignore[attr-defined]
    except SlackError as e:
        if e.error != "no_reaction":
            env.log(f"반응을 떼지 못함 ({reply.ts} {name}): {e}")


def _leave(env: Env, reply: Reply, why: str, result: str) -> str:
    """👀를 떼고 남긴다(D86). 다음 catch_up·봇 훑기가 처리한다."""
    _unreact(env, reply, EYES)
    env.log(f"답장 {reply.ts}: {result} ({why})")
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
    env.log(f"답장 {reply.ts}: 반영 (보고 {date}, 제외 {row['excluded']}, 되돌림 {row['undone']},"
            f" 못 함 {len(row['errors'])}개)")
    return row


def _finish(env: Env, reply: Reply, row: dict) -> None:
    """✅를 달고 👀를 뗀 뒤 되짚는 답. ✅가 이미 있었으면(앞에서 끝까지 했음) 답을 다시 하지 않는다."""
    fresh = _react(env, reply, CHECK)
    _unreact(env, reply, EYES)
    if fresh:
        env.api.call("chat.postMessage", channel=reply.channel, thread_ts=reply.thread_ts,  # type: ignore[attr-defined]
                     text=str(row.get("summary") or "반영함"))


def process_reply(env: Env, reply: Reply) -> str:
    """결과: applied, repaired, skipped-other, skipped-access, skipped-busy, llm-failed.
    SlackError·OSError는 그대로 낸다(부르는 쪽이 로그를 남기고 다음에 다시 본다)."""
    cfg = env.cfg
    if not _react(env, reply, EYES) and env.holder == "bot":
        env.log(f"답장 {reply.ts}: skipped-other (다른 봇이 처리 중)")
        return "skipped-other"
    date = find_by_message_ref(cfg, reply.thread_ts)
    if date is None:
        return _leave(env, reply, "보고 스레드가 아님", "skipped-other")
    row = _applied_row(cfg, reply.ts)
    if row is not None:
        _finish(env, reply, row)
        return "repaired"
    try:
        plan = interpret(env.llm, _report(env, date), reply.text, thread_history(cfg, reply.thread_ts))
    except LlmError as e:
        return _leave(env, reply, f"해석 실패: {e}", "llm-failed")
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
            row = _apply(env, reply, date, plan, lock)
    finally:
        if owned is not None:
            owned.release()
    _finish(env, reply, row)
    return result


# ---- 스레드 훑기 (루틴 catch_up과 봇 연결 때) ----

def _has_bot_check(msg: dict, bot_user_id: str) -> bool:
    for r in msg.get("reactions") or []:
        if r.get("name") == CHECK and bot_user_id in (r.get("users") or []):
            return True
    return False


def pending_replies(messages: List[dict], channel: str, user: str, bot_user_id: str) -> List[Reply]:
    """✅(봇)가 없는 사용자 답장. 부모, 다른 사용자, 봇 글, subtype 있는 글(고침·지움 등)은 뺀다."""
    out = []
    for m in messages:
        thread_ts = m.get("thread_ts")
        if not thread_ts or m.get("ts") == thread_ts:
            continue
        if m.get("user") != user or m.get("subtype") or m.get("bot_id"):
            continue
        if _has_bot_check(m, bot_user_id):
            continue
        out.append(Reply(channel, str(thread_ts), str(m["ts"]), str(m["user"]), str(m.get("text") or "")))
    return out


def _replies(api, channel: str, ts: str) -> List[dict]:
    out: List[dict] = []
    cursor = None
    while True:
        res = api.call("conversations.replies", channel=channel, ts=ts, cursor=cursor, limit=200)
        out += list(res.get("messages") or [])
        cursor = (res.get("response_metadata") or {}).get("next_cursor")
        if not res.get("has_more") or not cursor:
            return out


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


def sweep(env: Env, channel: str, user: str, today: str, days: int = CATCH_UP_DAYS) -> Tuple[int, int]:
    """최근 보고 스레드의 ✅ 없는 답장을 차례로 처리한다. (반영한 수, 미룬 수).
    한 스레드의 Slack 오류는 그 스레드만 건너뛴다."""
    bot_user_id = str(env.api.call("auth.test").get("user_id") or "")  # type: ignore[attr-defined]
    done = deferred = 0
    for date, ref in recent_report_refs(env.cfg, today, days):
        try:
            messages = _replies(env.api, channel, ref)
        except SlackError as e:
            env.log(f"보고 {date} 스레드를 읽지 못함 ({ref}): {e}")
            continue
        for reply in pending_replies(messages, channel, user, bot_user_id):
            try:
                result = process_reply(env, reply)
            except SlackError as e:
                env.log(f"답장 {reply.ts}: Slack 오류로 미룸: {e}")
                result = "slack-error"
            if result in APPLIED_STATES:
                done += 1
            else:
                deferred += 1
    return done, deferred


def catch_up(ctx: RunContext) -> StepResult:
    """루틴 단계 3: 보고 스레드를 다시 읽어 ✅ 없는 답장만 처리한다 (D31, D86). 루틴 lock 안에서 돈다."""
    messenger = ctx.messenger
    if not isinstance(messenger, SlackMessenger):
        return StepResult("skipped", "Slack 아님")
    env = Env(cfg=ctx.cfg, api=messenger.api, holder="routine", llm=ctx.llm, now=_now, log=ctx.log,
              device=ctx.cfg.device, store=ctx.store, lock=ctx.lock,
              report_for=lambda d: ctx.report if d == ctx.today else Report(ctx.cfg, d, None, None))
    try:
        channel = messenger.channel()
        done, deferred = sweep(env, channel, messenger.user, ctx.today)
    except SlackError as e:  # 보내기 실패와 같은 원칙: 단계를 실패시키지 않는다
        ctx.log(f"Slack 응답 점검을 하지 못함: {e}")
        return StepResult("ok", f"Slack 오류: {e.error}", {"applied": 0, "deferred": 0})
    return StepResult("ok", f"답장 {done}개 반영, {deferred}개 미룸", {"applied": done, "deferred": deferred})


# ---- 버튼 답 ----

def _notice(env: Env, channel: str, thread_ts: str, text: str) -> None:
    try:
        env.api.call("chat.postMessage", channel=channel, thread_ts=thread_ts, text=text)  # type: ignore[attr-defined]
    except SlackError as e:
        env.log(f"안내를 보내지 못함: {e}")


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


def main(args: List[str]) -> int:
    """launchd 상주 프로그램 (sb bot run). KeepAlive가 SuccessfulExit=false이므로 0으로 끝나면 다시 뜨지 않는다."""
    sys.stderr.write("sb bot: 아직 없음 (2b에서 만든다)\n")
    return 0
