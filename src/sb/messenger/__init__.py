"""메신저 인터페이스 (D75): 글 보내기, 파일 보내기, 버튼 질문과 답 받기.

설정(config.json의 messenger)으로 고른다.
- null → NullMessenger: 보낼 글을 ~/.second-brain/logs/messenger.log에 적기만 한다.
- {"type": "file", "dir": "~/.second-brain/outbox"} → FileMessenger (가짜 메신저, 2b 개발과 Slack 전 운영용)
- {"type": "slack", …} → sb.messenger.slack.SlackMessenger(cfg) (2b가 만든다)
  D89: SlackMessenger의 send_text·send_file·ask는 표준 라이브러리 urllib로 Web API를 부른다(루틴은 pydeps를 쓰지 않음).
  slack_sdk는 봇(sb bot run)의 Socket Mode에만 쓴다.

👀·✅ 반응과 스레드 다시 읽기는 Slack에만 있는 동작이라 여기에 두지 않는다(2b 안에 둔다).
"""
from __future__ import annotations

import importlib
import json
import random
import string
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Collection, List, Optional, Tuple

try:
    from typing import Protocol
except ImportError:  # pragma: no cover - 3.8+에는 있다
    Protocol = object  # type: ignore

from sb.config import LOG_DIR, Config
from sb.state import StateError, read_json, state_dir, write_json


class MessengerError(Exception):
    pass


QUESTION_KINDS = ("demote", "counter_evidence", "promote_full")  # D40, D19, D81


@dataclass(frozen=True)
class Question:
    qid: str
    kind: str
    text: str
    options: Tuple[Tuple[str, str], ...]  # (value, label)
    payload: dict = field(default_factory=dict)


def question_to_dict(q: Question) -> dict:
    return {"qid": q.qid, "kind": q.kind, "text": q.text, "options": [list(o) for o in q.options],
            "payload": q.payload}


def question_from_dict(d: dict) -> Question:
    return Question(str(d["qid"]), str(d["kind"]), str(d.get("text", "")),
                    tuple((str(v), str(l)) for v, l in d.get("options", [])), dict(d.get("payload") or {}))


class Messenger(Protocol):
    def send_text(self, text: str, thread: Optional[str] = None) -> str: ...

    def send_file(self, path: Path, comment: str = "", thread: Optional[str] = None) -> str: ...

    def ask(self, q: Question, thread: Optional[str] = None) -> str: ...


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class NullMessenger:
    """메신저가 없을 때. 보낼 것을 로그에 한 줄씩 적고 ref는 ""다."""

    def __init__(self, log_dir: Path):
        self.path = Path(log_dir) / "messenger.log"

    def _log(self, op: str, payload: dict) -> str:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(f"{_now_iso()} {op} {json.dumps(payload, ensure_ascii=False)}\n")
        except OSError as e:
            raise MessengerError(f"messenger.log에 쓰지 못함: {e}") from e
        return ""

    def send_text(self, text: str, thread: Optional[str] = None) -> str:
        return self._log("text", {"thread": thread, "text": text})

    def send_file(self, path: Path, comment: str = "", thread: Optional[str] = None) -> str:
        return self._log("file", {"thread": thread, "path": str(path), "comment": comment})

    def ask(self, q: Question, thread: Optional[str] = None) -> str:
        return self._log("ask", {"thread": thread, "question": question_to_dict(q)})


def get_messenger(cfg: Config, log_dir: Path = LOG_DIR) -> Messenger:
    conf = cfg.messenger
    if conf is None:
        return NullMessenger(log_dir)
    kind = conf.get("type")
    if kind == "file":
        from sb.messenger.file import FileMessenger
        return FileMessenger(Path(str(conf.get("dir") or "~/.second-brain/outbox")).expanduser())
    if kind == "slack":
        try:
            mod = importlib.import_module("sb.messenger.slack")
        except ImportError as e:
            raise MessengerError(f"Slack 메신저를 불러오지 못함: {e}") from e
        return mod.SlackMessenger(cfg)
    if kind == "works":
        mod = importlib.import_module("sb.messenger.works")
        return mod.WorksMessenger(cfg)
    raise MessengerError(f"모르는 messenger type: {kind!r}")


# ---- 버튼 질문 저장 (state/questions/<qid>.json) ----

def _questions_dir(cfg: Config) -> Path:
    return state_dir(cfg) / "questions"


def _question_path(cfg: Config, qid: str) -> Path:
    if not qid or "/" in qid or qid.startswith("."):
        raise MessengerError(f"잘못된 qid: {qid!r}")
    return _questions_dir(cfg) / f"{qid}.json"


def new_qid(kind: str, now: datetime) -> str:
    alphabet = string.ascii_lowercase + string.digits
    return f"{kind}-{now:%Y%m%d}-" + "".join(random.choice(alphabet) for _ in range(4))


def record_question(cfg: Config, q: Question) -> None:
    """처음이면 open, asked=[]로 저장한다. 이미 있으면 그대로. 보내기 전에 불러 질문을 잃지 않게 한다 (리뷰 3-3)."""
    path = _question_path(cfg, q.qid)
    if read_json(path) is None:
        write_json(path, {"v": 1, **question_to_dict(q), "status": "open", "asked": [], "answer": None})


def mark_asked(cfg: Config, qid: str, asked_on: str) -> None:
    """보낸 뒤 asked에 날짜를 더한다."""
    path = _question_path(cfg, qid)
    data = read_json(path)
    if data is None or asked_on in data.get("asked", []):
        return
    data["asked"] = list(data.get("asked", [])) + [asked_on]
    write_json(path, data)


def save_question(cfg: Config, q: Question, asked_on: str) -> None:
    """record_question + mark_asked (보낸 질문을 한 번에 기록)."""
    record_question(cfg, q)
    mark_asked(cfg, q.qid, asked_on)


def _load_all(cfg: Config, on_error: Optional[Callable[[str], None]] = None) -> List[dict]:
    folder = _questions_dir(cfg)
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.glob("*.json")):
        try:
            data = read_json(path)
        except StateError as e:
            if on_error is not None:
                on_error(f"WARN 질문 파일을 건너뜀 ({path.name}): {e}")
            continue
        if data:
            out.append(data)
    return out


def open_questions(cfg: Config, on_error: Optional[Callable[[str], None]] = None) -> List[Question]:
    """답 없는 질문. 깨진 파일(JSON·필드)은 그 파일만 건너뛰고 on_error에 WARN 한 줄을 넘긴다 (리뷰 3-2)."""
    out = []
    for d in _load_all(cfg, on_error):
        if d.get("status") != "open":
            continue
        try:
            out.append(question_from_dict(d))
        except (KeyError, TypeError, ValueError) as e:
            if on_error is not None:
                on_error(f"WARN 질문 파일을 건너뜀 ({d.get('qid')}): {type(e).__name__}: {e}")
    return out


def answered_questions(cfg: Config, kinds: Collection[str],
                       on_error: Optional[Callable[[str], None]] = None) -> List[Tuple[Question, dict]]:
    """답한 질문과 그 답 기록({"value","by","at"}). kind가 kinds 안인 것만. 처리기 안에서 끊겨 answered로 남은 질문을
    2c가 찾아 마저 하는 데 쓴다(2b 계약). 깨진 파일은 open_questions처럼 건너뛴다."""
    out = []
    for d in _load_all(cfg, on_error):
        if d.get("status") != "answered" or d.get("kind") not in kinds or not isinstance(d.get("answer"), dict):
            continue
        try:
            out.append((question_from_dict(d), dict(d["answer"])))
        except (KeyError, TypeError, ValueError) as e:
            if on_error is not None:
                on_error(f"WARN 질문 파일을 건너뜀 ({d.get('qid')}): {type(e).__name__}: {e}")
    return out


def set_question_ref(cfg: Config, qid: str, ref: Optional[str] = None, thread_room: Optional[str] = None) -> None:
    """질문 글의 메시지 ref와 (Works) 스레드 방을 적는다. 준 값만 덮어쓴다."""
    path = _question_path(cfg, qid)
    data = read_json(path)
    if data is None:
        return
    changed = False
    for k, v in (("message_ref", ref), ("thread_room", thread_room)):
        if v and data.get(k) != v:
            data[k] = v
            changed = True
    if changed:
        write_json(path, data)


def question_ref(cfg: Config, qid: str) -> Tuple[Optional[str], Optional[str]]:
    data = read_json(_question_path(cfg, qid)) or {}
    ref, room = data.get("message_ref"), data.get("thread_room")
    return (str(ref) if ref else None, str(room) if room else None)


def find_question_by_ref(cfg: Config, ref: str, on_error: Optional[Callable[[str], None]] = None
                         ) -> Optional[Question]:
    """질문 글 ref로 질문을 찾는다(status와 상관없이)."""
    for d in _load_all(cfg, on_error):
        if ref and d.get("message_ref") == ref:
            try:
                return question_from_dict(d)
            except (KeyError, TypeError, ValueError):
                return None
    return None


def load_question(cfg: Config, qid: str) -> Optional[Question]:
    data = read_json(_question_path(cfg, qid))
    return question_from_dict(data) if data else None


def question_asked(cfg: Config, qid: str) -> List[str]:
    """질문을 보낸 날짜 목록. 없으면 []."""
    data = read_json(_question_path(cfg, qid))
    return list(data.get("asked", [])) if data else []


def mark_answered(cfg: Config, qid: str, value: str, by: str, now: datetime) -> bool:
    """open이면 answered로 바꾸고 True. 없거나 이미 답했으면 False (두 봇 겹침 방지)."""
    path = _question_path(cfg, qid)
    data = read_json(path)
    if not data or data.get("status") != "open":
        return False
    data["status"] = "answered"
    data["answer"] = {"value": value, "by": by, "at": now.isoformat()}
    write_json(path, data)
    return True


def reopen_question(cfg: Config, qid: str) -> None:
    """answered를 open으로 되돌린다(처리기 실패). 답 기록은 지운다."""
    path = _question_path(cfg, qid)
    data = read_json(path)
    if not data or data.get("status") != "answered":
        return
    data["status"] = "open"
    data.pop("answer", None)
    write_json(path, data)


ANSWER_HANDLERS = {
    "demote": "sb.curate:on_demote_answer",
    "counter_evidence": "sb.curate:on_counter_evidence_answer",
    "promote_full": "sb.curate:on_promote_full_answer",
}


def _resolve(target: str) -> Callable:
    module, _, name = target.partition(":")
    return getattr(importlib.import_module(module), name)


def dispatch_answer(cfg: Config, qid: str, value: str, by: str, now: datetime) -> str:
    """버튼 답을 처리기에 넘기고 되짚는 한 줄을 돌려준다. 봇(2b)과 루틴의 Slack 응답 점검이 부른다."""
    q = load_question(cfg, qid)
    if q is None:
        return "없는 질문"
    if q.options and value not in [v for v, _ in q.options]:
        return f"모르는 답: {value}"
    target = ANSWER_HANDLERS.get(q.kind)  # 처리기를 먼저 확인한다: 없으면 질문을 open으로 둔다 (리뷰 2-4)
    if target is None:
        raise MessengerError(f"처리기가 없는 질문 종류: {q.kind}")
    handler = _resolve(target)
    if not mark_answered(cfg, qid, value, by, now):  # 먼저 표시해 두 봇이 겹쳐 처리하지 않게 한다
        return "이미 처리됨"
    try:
        return str(handler(cfg, q, value, now))
    except BaseException:
        reopen_question(cfg, qid)  # 처리기가 실패하면 다시 답할 수 있게 되돌린다
        raise
