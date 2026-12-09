"""버튼 답 처리기 (강등 D40, 반증 D60, 자리 부족 D81). 봇 lock 안에서 불리고 LLM을 부르지 않는다.

모든 효과는 "목표 상태면 건너뜀"이라 두 번 불려도 한 번과 같다. 마지막 쓰기가 decisions.applied[qid]를 적는다.
처리기 안에서 끊겨 answered로 남은 질문은 다음 루틴 7단계 첫머리(recheck_answers)가 같은 apply_effect로 마저 한다.
"답한 날"은 질문 파일의 answer.at이다(다시 적용해도 같은 날). 처리기가 바꾼 것은 보고 항목으로 올리지 않는다(2c 결정 1).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Callable, List, Optional

from sb.config import Config
from sb.curate.decisions import read_decisions, write_decisions
from sb.curate.facts import id_list, load_notes, moved_by_run, read_note, to_date
from sb.curate.indexes import lines_cap, write_important
from sb.messenger import Question, answered_questions
from sb.notes import NoteStore, OpError

QUESTION_KINDS = ("demote", "promote_full", "counter_evidence")
RECHECK_DAYS = 30  # 이보다 오래된 답은 다시 확인하지 않는다(applied는 90일 남으므로 그 안의 것은 모두 걸러진다)

DEMOTE_OPTIONS = (("demote", "내리기"), ("keep", "유지"))
RAISE_OPTION = ("raise", "상한 늘리기")
PROMOTE_FULL_OPTIONS = (("swap", "바꾸기"), ("skip", "올리지 않음"))
COUNTER_OPTIONS = (("keep", "유지"), ("revise", "고쳐 쓰기"), ("archive", "보관"))


def josa(word: str, pair: str) -> str:
    """단어 뒤 조사(pair="을를"·"은는"·"이가"·"으로"). 한글로 끝나지 않으면 둘 다 적는다."""
    last = word[-1:] if word else ""
    if not ("가" <= last <= "힣"):
        return f"{word}{pair[0]}({pair[1]})" if pair != "으로" else f"{word}(으)로"
    jong = (ord(last) - 0xAC00) % 28
    if pair == "으로":
        return f"{word}{'으로' if jong not in (0, 8) else '로'}"
    return f"{word}{pair[0] if jong else pair[1]}"


def _top(store: NoteStore, note_id: str) -> Optional[str]:
    """노트의 맨 위 폴더. 없거나 고칠 수 없는(중복) 노트면 None."""
    path = store.ids.get(note_id)
    return store.rel(path).split("/", 1)[0] if path is not None else None


def _title(q: Question, key: str, store: NoteStore, note_id: str) -> str:
    title = q.payload.get(key)
    if title:
        return str(title)
    path = store.ids.get(note_id)
    return path.stem if path is not None else note_id


def _move(store: NoteStore, note_id: str, to: str) -> str:
    """목표 계층이면 건너뜀. 돌려주는 것: moved·already·gone·failed:<이유>."""
    top = _top(store, note_id)
    if top is None or top == "archive":
        return "gone"
    if top == to:
        return "already"
    try:
        store.move_tier(note_id, to)
    except OpError as e:  # 다시 해도 같은 이유로 실패한다: 답은 처리한 것으로 두고 이유를 되짚는다
        return f"failed:{e}"
    return "moved"


def _why(result: str) -> str:
    return "노트가 없음" if result == "gone" else result[len("failed:"):]


def _can_go_up(store: NoteStore, note_id: str) -> str:
    """X를 올릴 수 있으면 "", 아니면 _move와 같은 모양의 실패. 노트는 facts.read_note로 읽는다(같은 판정)."""
    if _top(store, note_id) not in ("base", "important"):
        return "gone"
    try:
        read_note(store, note_id)
    except OpError as e:
        return f"failed:{e}"
    return ""


def _sessions_when_asked(q: Question, store: NoteStore, note_id: str) -> List[str]:
    """"올리지 않음"의 기준 세션: 질문 때(사용자가 본 때) 적어 둔 것. 그 전 질문이면 노트에서 읽고, 못 읽으면 없음."""
    if isinstance(q.payload.get("x_sessions"), list):
        return id_list(q.payload["x_sessions"])
    try:
        return id_list(read_note(store, note_id).meta.get("sessions"))
    except OpError:
        return []


def _rewrite_index(cfg: Config, store: NoteStore, decisions: dict) -> None:
    write_important(store, load_notes(store), len(decisions["lines_raised"]))


def apply_effect(cfg: Config, store: NoteStore, q: Question, value: str, answered_on: str) -> str:
    """효과를 적용하고 되짚는 한 줄을 돌려준다. 노트 쓰기 → 장기 인덱스 → decisions(applied 포함) 한 번 쓰기."""
    p = q.payload
    d = read_decisions(cfg)
    line = f"모르는 답: {value}"
    if q.kind == "demote":
        note_id = str(p.get("note_id", ""))
        title = _title(q, "title", store, note_id)
        if value == "demote":
            r = _move(store, note_id, "base")
            line = {"moved": f"{josa(title, '을를')} 단기기억으로 내림", "already": f"{josa(title, '은는')} 이미 단기기억",
                    "gone": f"{title}: 노트가 없음"}.get(r, f"{josa(title, '을를')} 내리지 못함 ({r[7:]})")
            _rewrite_index(cfg, store, d)
        elif value == "keep":
            d["keep"][note_id] = max(str(d["keep"].get(note_id, "")), answered_on)
            line = f"{josa(title, '을를')} 유지 (90일 동안 다시 묻지 않음)"
        elif value == "raise":
            if q.qid not in d["lines_raised"]:
                d["lines_raised"].append(q.qid)
            _rewrite_index(cfg, store, d)
            line = f"장기기억 줄 상한을 {lines_cap(len(d['lines_raised']))}줄로 늘림"
    elif q.kind == "promote_full":
        x, y = str(p.get("x", "")), str(p.get("y", ""))
        x_title, y_title = _title(q, "x_title", store, x), _title(q, "y_title", store, y)
        if value == "swap":
            # 목표(X 올림)가 되어야 대가(Y 내림)를 치른다 (리뷰 1 #3). X를 먼저 읽어 전제를 확인하고 먼저 올린다.
            # 그래서 X를 올릴 수 없으면 아무것도 바뀌지 않고, 중간에 끊기면 "X만 올라감"(다시 불리면 Y를 마저 내림)이다.
            # Y를 내리는 것은 X를 이 답으로 올린 대가다 (리뷰 3). X가 다른 길(자리가 나서 정리가 올림, 손으로 옮김)로 이미
            # 올라가 있으면 Y는 그대로 둔다. "이 답으로 올렸나"는 X의 move_tier 사본의 run_id(answer-<qid>)로 본다:
            # 처리기가 X를 옮긴 뒤 끊겨 다시 불려도 같은 답이 올린 것이므로 Y를 마저 내린다(멱등).
            rx = _can_go_up(store, x) or _move(store, x, "important")
            if rx == "already" and not moved_by_run(cfg.brain_root, x, store.run_id):
                line = f"{josa(x_title, '은는')} 이미 장기기억에 있음 ({josa(y_title, '은는')} 그대로 둠)"
            elif rx in ("moved", "already"):
                ry = _move(store, y, "base")
                line = f"{josa(y_title, '을를')} 내리고 {josa(x_title, '을를')} 올림" if ry in ("moved", "already") \
                    else f"{josa(x_title, '을를')} 올림 ({y_title}: {_why(ry)})"
            else:
                line = f"{josa(x_title, '을를')} 올리지 못함 ({_why(rx)})"
            _rewrite_index(cfg, store, d)
        elif value == "skip":
            if d["skip"].get(x, {}).get("date") != answered_on:
                d["skip"][x] = {"date": answered_on, "sessions": _sessions_when_asked(q, store, x)}
            line = f"{josa(x_title, '은는')} 올리지 않음 (새 근거가 쌓이면 다시 후보)"
    elif q.kind == "counter_evidence":
        pattern = str(p.get("pattern", ""))
        title = _title(q, "title", store, pattern)
        if value == "keep":
            ack = list(d["counter_ack"].get(pattern) or [])
            ack += [o for o in id_list(p.get("counter")) if o not in ack]
            d["counter_ack"][pattern] = ack
            line = f"패턴 {title} 유지"
        elif value == "revise":
            d["revise"].setdefault(pattern, answered_on)
            line = f"다음 정리 때 {josa(title, '을를')} 반증을 반영해 고쳐 씀"
        elif value == "archive":
            top = _top(store, pattern)
            if top is None:
                line = f"{title}: 노트가 없음"
            elif top == "archive":
                line = f"{josa(title, '은는')} 이미 보관됨"
            else:
                try:
                    store.archive(pattern, "모순")
                    line = f"{josa(title, '을를')} 보관함(모순)"
                except OpError as e:
                    line = f"{josa(title, '을를')} 보관하지 못함 ({e})"
            _rewrite_index(cfg, store, d)
    d["applied"][q.qid] = answered_on
    write_decisions(cfg, d, answered_on)
    return line


def handle(cfg: Config, q: Question, value: str, now: datetime) -> str:
    """처리기 본체. run_id를 answer-<qid>로 고정해 같은 답의 고치기 전 사본 이름이 이어진다."""
    store = NoteStore(cfg.brain_root, f"answer-{q.qid}", now)
    store.scan()
    return apply_effect(cfg, store, q, value, now.date().isoformat())


def recheck_answers(cfg: Config, now: datetime, log: Callable[[str], None]) -> List[str]:
    """답했는데 applied에 없는(처리기 안에서 끊긴) 질문을 마저 적용한다. 적용한 qid 목록."""
    applied = read_decisions(cfg)["applied"]
    cutoff = now.date() - timedelta(days=RECHECK_DAYS)
    done = []
    for q, answer in answered_questions(cfg, QUESTION_KINDS, on_error=log):
        if q.qid in applied:
            continue
        day: Optional[date] = to_date(answer.get("at"))
        if day is None or day < cutoff:
            continue
        store = NoteStore(cfg.brain_root, f"answer-{q.qid}", now)
        store.scan()
        try:  # 실패의 단위는 질문 하나다. 쓰기 OSError만 단계를 멈춘다(다음에 다시 하면 될 수 있음)
            apply_effect(cfg, store, q, str(answer.get("value")), day.isoformat())
        except OpError as e:
            log(f"버튼 답 다시 적용 실패: {q.qid}: {e}")
            continue
        log(f"버튼 답 마저 적용: {q.qid}")
        done.append(q.qid)
    return done
