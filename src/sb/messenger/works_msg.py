"""NAVER WORKS 메시지 모양 (설계 4·6.3): 메시지 키, 시각, escape, 길이, 조각, 보고 노트 → 글자.

호출은 하지 않는다. 받은 메시지 필드: channelId, messageId(방마다 1부터), messageType(NORMAL·UNKNOWN…),
messageStatus(RECALLED…), sender{id, type(user·bot·system)}, content, createdTime(초 단위 +09:00),
threadChannelId(답글이 생긴 원글만).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple

WORKS_MAX = 2000
KST = timezone(timedelta(hours=9))
_KEY_RE = re.compile(r"^W:(\d{10}):([^:]+):(\d{10})$")


@dataclass(frozen=True)
class WMsg:
    room: str
    id: int
    sec: int
    key: str
    sender_id: Optional[str]
    sender_type: Optional[str]
    type: Optional[str]
    status: Optional[str]
    content: str
    thread_room: Optional[str]


def escape(s: str) -> str:
    """보낼 content: & < > 를 엔티티로. 멘션 토큰은 이 뒤에 붙인다."""
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def unescape(s: str) -> str:
    """받은 content를 escape 전 모양으로."""
    return re.sub(r"&(lt|gt|amp);", lambda m: {"lt": "<", "gt": ">", "amp": "&"}[m.group(1)], s)


def works_len(s: str) -> int:
    """Works가 재는 길이: escape 뒤 코드 포인트."""
    return len(escape(s))


def works_key(sec: int, room: str, id: int) -> str:
    if not room or ":" in room:
        raise ValueError("방 ID에 ':'가 있음")
    if sec < 0 or id < 0 or sec >= 10 ** 10 or id >= 10 ** 10:
        raise ValueError("시각·번호 범위 밖")
    return f"W:{sec:010d}:{room}:{id:010d}"


def parse_key(key: str) -> Optional[Tuple[int, str, int]]:
    m = _KEY_RE.match(str(key or ""))
    if not m:
        return None
    return int(m.group(1)), m.group(2), int(m.group(3))


def time_sec(created: object) -> Optional[int]:
    if not isinstance(created, str) or not created:
        return None
    try:
        dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return int(dt.timestamp())


def base_time(sec: int) -> str:
    """baseTime 값(KST, 초 단위)."""
    return datetime.fromtimestamp(sec, KST).strftime("%Y-%m-%dT%H:%M:%S+09:00")


def read_msg(m: dict, room: str) -> Optional[WMsg]:
    """응답 메시지 하나 → WMsg. 방·번호·시각이 없거나 이상하면 None."""
    if not isinstance(m, dict) or not room or ":" in room:
        return None
    raw = m.get("messageId")
    if isinstance(raw, str) and re.fullmatch(r"\d{1,10}", raw):
        mid = int(raw)
    elif isinstance(raw, int) and not isinstance(raw, bool) and 0 <= raw < 10 ** 10:
        mid = raw
    else:
        return None
    sec = time_sec(m.get("createdTime"))
    if sec is None:
        return None
    try:
        key = works_key(sec, room, mid)
    except ValueError:
        return None
    sender = m.get("sender") if isinstance(m.get("sender"), dict) else {}
    sid, stype = sender.get("id"), sender.get("type")
    thread = m.get("threadChannelId")
    return WMsg(room=room, id=mid, sec=sec, key=key,
                sender_id=sid if isinstance(sid, str) else None,
                sender_type=stype.lower() if isinstance(stype, str) else None,
                type=m.get("messageType") if isinstance(m.get("messageType"), str) else None,
                status=m.get("messageStatus") if isinstance(m.get("messageStatus"), str) else None,
                content=unescape(m.get("content")) if isinstance(m.get("content"), str) else "",
                thread_room=thread if isinstance(thread, str) and thread and ":" not in thread else None)


def _cut(line: str, room: int) -> Tuple[str, str]:
    n = 0
    for i, ch in enumerate(line):
        w = works_len(ch)
        if n + w > room:
            if i == 0:
                raise ValueError("조각 상한이 너무 작음")
            return line[:i], line[i:]
        n += w
    return line, ""


def split_chunks(text: str, max_len: int = WORKS_MAX, head_room: int = 0) -> List[str]:
    """escape 전 글 → 조각들. 각 조각은 머리 (k/n)와 head_room까지 넣어 escape 뒤 max_len 안이다.
    줄 경계에서 자르고 한 줄이 넘으면 코드 포인트로 자른다. 경계의 빈 줄과 공백만 남은 조각은 버린다."""
    limit = max_len - head_room
    if works_len(text) <= limit:
        return [text]
    for digits in range(1, 7):
        head = f"({'9' * digits}/{'9' * digits})\n"
        room = limit - works_len(head)
        parts: List[str] = []
        cur: Optional[str] = None

        def push() -> None:
            nonlocal cur
            if cur is not None:
                v = cur.strip("\n")
                if v.strip():
                    parts.append(v)
            cur = None

        for line in text.split("\n"):
            if cur is not None and works_len(cur) + 1 + works_len(line) <= room:
                cur += "\n" + line
                continue
            push()
            while works_len(line) > room:
                a, line = _cut(line, room)
                if a.strip():
                    parts.append(a)
            cur = line
        push()
        if len(str(len(parts))) <= digits:
            return [f"({k + 1}/{len(parts)})\n{p}" for k, p in enumerate(parts)]
    raise ValueError("조각이 너무 많음")


def to_plain(markdown: str) -> str:
    """보고 노트가 쓰는 문법만 글자로: 제목, 목록, [[위키 링크]]."""
    out = []
    for line in markdown.split("\n"):
        if line.startswith("# "):
            line = "■ " + line[2:]
        elif line.startswith("## ") or line.startswith("### "):
            line = "[" + line.split(" ", 1)[1] + "]"
        elif line.startswith("- "):
            line = "· " + line[2:]
        out.append(re.sub(r"\[\[([^\]]+)\]\]", r"「\1」", line))
    return "\n".join(out).rstrip("\n")
