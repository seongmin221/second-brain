"""NAVER WORKS 채널 메신저 (설계 6.1·6.3·6.4). 루틴과 봇이 같이 쓰고 표준 라이브러리만 쓴다(D89).

설정(config.json의 messenger):
    {"type": "works", "base": "<API 주소>", "channel": "<채널 ID>", "user": "<사용자 ID>", "sender": "<보내는 계정 ID>"}
토큰은 Keychain에서만 읽는다: 서비스 dev.second-brain.<purpose>.works-msg, 계정 second-brain.

- 글 맨 앞에 `<@user>` 멘션 한 줄. 예외는 처리 표시 글과 보고 본문 조각(mention=False).
- 2,000자(escape 뒤)를 넘으면 줄 경계에서 나눠 (k/n)을 붙인다.
- 메시지 키 W:<초>:<방>:<messageId>. 스레드 답글 응답의 channelId(스레드 방)를 thread_rooms에 둔다.
- 결과 불명이면 보낸 시각 −1초 ~ +120초 안의 보내는 계정 글에서 같은 본문을 찾는다(같은 프로세스 안이라 본문을 직접
  비교한다. 설계 6.4의 HMAC 지문 대신, 계획의 판단). 만든 글이 목록에 보이기까지 늦을 수 있어 LOOKUP_SETTLE초씩
  기다린 뒤 찾는다(못 찾으면 한 번 더 기다려 찾는다).
- 응답 작성자가 sender가 아니면(다른 계정 토큰) 이 프로세스는 더 보내지 않는다. 다른 계정 토큰도 읽기는 성공하므로
  wrong-sender 기록은 읽기 성공으로 지우지 않고, 작성자가 맞는 보내기가 성공해야 지운다.
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from sb.config import SB_HOME, Config
from sb.messenger import MessengerError, Question
from sb.messenger.works_api import (WorksApi, WorksError, clear_fault, read_fault, read_token, record_fault,
                                       works_service)
from sb.messenger.works_msg import WMsg, escape, parse_key, read_msg, split_chunks, to_plain

LOOKUP_BEFORE = 1
LOOKUP_AFTER = 120
LOOKUP_PAGES = 3
LOOKUP_SETTLE = (2.0, 5.0)
FIELDS = ("base", "channel", "user", "sender")


class WorksMessenger:
    def __init__(self, cfg: Config, api: Optional[WorksApi] = None, *, sb_home: Path = SB_HOME,
                 wallclock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 log: Optional[Callable[[str], None]] = None):
        conf = cfg.messenger or {}
        values = {}
        for k in FIELDS:
            v = conf.get(k)
            if not isinstance(v, str) or not v.strip():
                raise MessengerError(f"messenger.{k}(Works)가 없음")
            values[k] = v.strip()
        if values["user"] == values["sender"]:
            raise MessengerError("messenger.user와 messenger.sender가 같음 (보내는 계정은 따로 둔다)")
        self.cfg = cfg
        self.base = values["base"]
        self._channel = values["channel"]
        self.user = values["user"]
        self.sender = values["sender"]
        self.sb_home = Path(sb_home)
        self._wallclock = wallclock
        self.wallclock = wallclock  # 연결부(works_link)가 같은 시계·sleep을 쓴다
        self.sleep = sleep
        self.thread_rooms: Dict[str, str] = {}
        self.blocked = False
        self._sender_ok = False
        if api is None:
            api = WorksApi(self.base, lambda: read_token(works_service(cfg.purpose)), on_fault=self._on_fault,
                           log=log)
        self.api = api

    def _on_fault(self, err: Optional[WorksError]) -> None:
        if err is None:
            if (read_fault(self.cfg, self.sb_home) or {}).get("kind") != "wrong-sender":
                clear_fault(self.cfg, self.sb_home)
        else:
            record_fault(self.cfg, err, datetime.now().astimezone(), self.sb_home)

    def channel(self) -> str:
        return self._channel

    # ---- 보내기 ----

    def _head(self) -> str:
        return f"<@{self.user}>\n"

    def parts(self, text: str, mention: bool = True) -> List[str]:
        """보낼 조각들(escape 전, 멘션 머리 없이)."""
        return split_chunks(text, head_room=len(self._head()) if mention else 0)

    def post_in_thread(self, text: str, parent_key: Optional[str], mention: bool = True, skip: int = 0) -> str:
        """글 하나(넘으면 조각들)를 채널(parent_key 없음) 또는 그 원글의 스레드에 보낸다. 보낸 첫 조각의 키.
        skip: 이미 간 앞 조각 수(끊긴 되짚기를 이어 보낼 때). 그 조각들은 보내지 않는다."""
        head = self._head() if mention else ""
        parts = self.parts(text, mention)[skip:]
        if not parts or not (head or text.strip()):  # 공백만 있는 글은 Works가 400을 낸다
            raise MessengerError("보낼 글이 비어 있음")
        keys = [self._post_one(head + escape(p), p, parent_key, mention).key for p in parts]
        return keys[0]

    def _post_one(self, content: str, plain: str, parent_key: Optional[str], mentioned: bool) -> WMsg:
        op = "post" if parent_key is None else "thread"
        if self.blocked:
            raise WorksError(op, "wrong-sender")
        parent_id = None
        if parent_key is not None:
            parsed = parse_key(parent_key)
            if parsed is None:
                raise MessengerError("Works 원글 키가 아님")
            parent_id = parsed[2]
        sent_at = int(self._wallclock())
        try:
            resp = (self.api.post(self._channel, content) if parent_id is None
                    else self.api.reply(self._channel, parent_id, content))
        except WorksError as e:
            if e.sent != "maybe":
                raise
            found = None
            for settle in LOOKUP_SETTLE:
                self.sleep(settle)
                found = self._lookup(plain, mentioned, parent_key, sent_at)
                if found is not None:
                    break
            if found is None:
                raise
            resp = found
        sender = (resp.get("sender") or {}).get("id") if isinstance(resp.get("sender"), dict) else None
        if sender != self.sender:
            self.blocked = True
            err = WorksError(op, "wrong-sender")
            self._on_fault(err)
            raise err
        if not self._sender_ok:  # 이 프로세스의 첫 보내기 성공: wrong-sender까지 모든 고장 기록을 지운다
            self._sender_ok = True
            clear_fault(self.cfg, self.sb_home)
        w = read_msg(resp, str(resp.get("channelId") or ""))
        if w is None:
            raise WorksError(op, "bad-response", sent="maybe")
        if parent_key is not None:
            self.thread_rooms[parent_key] = w.room
        return w

    def _lookup(self, plain: str, mentioned: bool, parent_key: Optional[str], sent_at: int) -> Optional[dict]:
        room = self._channel if parent_key is None else (self.thread_rooms.get(parent_key)
                                                         or self._room_from_parent(parent_key))
        if room is None:
            return None
        cursor: Optional[str] = None
        for _ in range(LOOKUP_PAGES):
            try:
                msgs, cursor = (self.api.list(room, cursor=cursor, count=50) if cursor
                                else self.api.list(room, base_sec=sent_at - LOOKUP_BEFORE, count=50))
            except WorksError:
                return None
            for m in msgs:
                w = read_msg(m, room)
                if w is None:
                    continue
                if w.sec > sent_at + LOOKUP_AFTER:
                    return None
                if w.sender_id == self.sender and body_of(w.content, mentioned) == plain:
                    return {**m, "channelId": room}
            if not cursor:
                return None
        return None

    def _room_from_parent(self, parent_key: str) -> Optional[str]:
        """원글을 채널에서 시각으로 찾아 threadChannelId (결과 불명인 첫 답글의 방)."""
        parsed = parse_key(parent_key)
        if parsed is None:
            return None
        try:
            msgs, _ = self.api.list(self._channel, base_sec=parsed[0], count=50)
        except WorksError:
            return None
        for m in msgs:
            w = read_msg(m, self._channel)
            if w is not None and w.id == parsed[2]:
                if w.thread_room:
                    self.thread_rooms[parent_key] = w.thread_room
                return w.thread_room
        return None

    def send_text(self, text: str, thread: Optional[str] = None, mention: bool = True) -> str:
        return self.post_in_thread(text, thread, mention)

    def send_file(self, path: Path, comment: str = "", thread: Optional[str] = None) -> str:
        if thread is None:
            raise MessengerError("Works는 파일을 올릴 수 없어 보고 스레드가 있어야 본문을 보냄")
        try:
            md = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise MessengerError(f"보낼 파일을 읽지 못함: {Path(path).name} ({type(e).__name__})") from e
        text = to_plain(md)
        if comment:
            text = f"{comment}\n\n{text}"
        return self.post_in_thread(text, thread, mention=False)  # 본문 조각은 멘션하지 않는다 (사용자 결정)

    def ask(self, q: Question, thread: Optional[str] = None) -> str:
        """질문은 보고 스레드가 아니라 채널 최상위 글로 (설계 6.4)."""
        text = f"[질문 {q.qid}] {q.text}\n{choices_line(q)}\n이 글의 스레드에 번호로 답해 주세요."
        return self.post_in_thread(text, None)

    def reask(self, q: Question, ref: str) -> Optional[str]:
        """답 없는 질문을 같은 질문 글의 스레드에서 다시 묻는다. 스레드 방 ID."""
        self.post_in_thread(f"아직 답 없음 · {choices_line(q)}", ref)
        return self.thread_rooms.get(ref)

    def thread_room(self, ref: str) -> Optional[str]:
        return self.thread_rooms.get(ref)


def choices_line(q: Question) -> str:
    return "  ".join(f"{i + 1}. {label}" for i, (_, label) in enumerate(q.options))


def body_of(content: str, mentioned: bool) -> str:
    """받은 content에서 멘션 머리 줄을 뺀 본문(받은 멘션은 @표시이름으로 바뀌어 온다)."""
    if not mentioned:
        return content
    return content.split("\n", 1)[1] if "\n" in content else ""


__all__: List[str] = ["WorksMessenger", "choices_line", "body_of", "read_token"]
