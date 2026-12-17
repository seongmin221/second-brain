"""가짜 NAVER WORKS 사용자 메시지 API. urllib opener 자리에 들어가는 HTTP 대역이다.

테스트는 진짜 WorksApi를 이 대역 위에서 쓴다(`fake.api`). 흉내 내는 동작(meat-ball test/fake-works.ts 기준):
- 방마다 messageId는 1부터, createdTime은 초 단위 +09:00, baseTime은 그 시각 포함, asc, count, 마지막 쪽 nextCursor null
- 스레드 답글이 원글에 threadChannelId를 만들고, 답글 응답의 channelId는 스레드 방
- 받은 content는 원문을 received에 두고, `<@X>`는 `@이름X`로 바꾼 뒤 escape를 풀어 저장한다
- 2xx가 아니면 urllib.error.HTTPError, 한도 헤더 ratelimit-remaining·ratelimit-reset
- list_delay초: 만든 글이 목록 읽기에 보이기까지의 지연(기본 0). 보내기 응답에는 바로 나온다
"""
from __future__ import annotations

import email.message
import io
import json
import re
import urllib.error
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from sb.messenger.works_api import WorksApi

KST = timezone(timedelta(hours=9))
BASE = "https://works.example.invalid/v1.0/"
START = datetime(2026, 12, 16, 10, 0, 0, tzinfo=KST).timestamp()
_PATH = re.compile(r"^users/me/channels/([^/]+)/(messages|members)(?:/(\d+)/thread)?$")


class _Resp:
    def __init__(self, body: bytes, headers: dict, status: int = 200):
        self._body = body
        self.headers = headers
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return self._body if n < 0 else self._body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _headers(d: dict) -> email.message.Message:
    m = email.message.Message()
    for k, v in d.items():
        m[k] = str(v)
    return m


class FakeWorks:
    def __init__(self, channel: str = "CH", user: str = "UME", sender: str = "USB", token: str = "pat-fake",
                 now=None):
        self.channel = channel
        self.user = user
        self.sender = sender
        self.token = token
        self._t = START
        self._now = now
        self.base = BASE
        self.rooms: Dict[str, List[dict]] = {channel: []}
        self.calls: List[Tuple[str, str]] = []
        self.received: List[str] = []
        self.post_sender = sender
        self.members_list = [{"userId": user, "userName": "나", "joinedTime": "2026-12-01T09:00:00+09:00"},
                             {"userId": sender, "userName": "봇계정", "joinedTime": "2026-12-01T09:00:00+09:00"}]
        self._status: Dict[str, List[Tuple[int, dict]]] = {}
        self._drop: Dict[str, int] = {}
        self._thread_seq = 0
        self.list_delay = 0.0
        self.forbidden: set = set()  # list가 403인 방 (보내는 계정이 그 방에 접근할 수 없음)
        self.api = WorksApi(self.base, lambda: self.token, opener=self.http, clock=self.now, sleep=self.advance)

    # ---- 시계 ----

    def now(self) -> float:
        return self._now() if self._now is not None else self._t

    def advance(self, s: float) -> None:
        self._t += max(0.0, float(s))

    # ---- 테스트 도우미 ----

    def _view(self, m: dict) -> dict:
        return dict(m)

    def _add(self, room: str, content: str, sender: str, sec: Optional[int], type_: str = "NORMAL",
             sender_type: str = "user") -> dict:
        lst = self.rooms[room]
        sec = int(self.now()) if sec is None else int(sec)
        m = {"channelId": room, "messageId": str(len(lst) + 1), "messageType": type_, "messageStatus": "NORMAL",
             "sender": {"id": sender, "type": sender_type}, "content": content,
             "createdTime": datetime.fromtimestamp(sec, KST).strftime("%Y-%m-%dT%H:%M:%S+09:00"), "_sec": sec,
             "_at": self.now()}
        lst.append(m)
        return m

    def _thread(self, parent_id: int) -> str:
        p = self._find(self.channel, parent_id)
        if "threadChannelId" not in p:
            self._thread_seq += 1
            p["threadChannelId"] = f"thr{self._thread_seq}"
            self.rooms[p["threadChannelId"]] = []
        return p["threadChannelId"]

    def _find(self, room: str, mid: int) -> dict:
        for m in self.rooms.get(room, []):
            if int(m["messageId"]) == int(mid):
                return m
        raise KeyError(mid)

    def says(self, content: str, thread: Optional[int] = None, sender: Optional[str] = None,
             sec: Optional[float] = None, type: str = "NORMAL") -> dict:
        room = self.channel if thread is None else self._thread(thread)
        return self._add(room, content, sender or self.user, sec, type)

    def room(self, room: str) -> List[dict]:
        return list(self.rooms.get(room, []))

    def sent(self) -> List[dict]:
        return [m for ms in self.rooms.values() for m in ms if m["sender"]["id"] == self.sender]

    def thread_room_of(self, parent_id: int) -> Optional[str]:
        return self._find(self.channel, parent_id).get("threadChannelId")

    def next_status(self, op: str, status: int, headers: Optional[dict] = None) -> None:
        self._status.setdefault(op, []).append((status, headers or {}))

    def drop_after_create(self, op: str) -> None:
        self._drop[op] = self._drop.get(op, 0) + 1

    def ops(self) -> List[str]:
        return [c[0] for c in self.calls]

    # ---- HTTP ----

    def _error(self, url: str, status: int, headers: Optional[dict] = None):
        body = json.dumps({"code": f"E{status}", "description": "x"}).encode()
        return urllib.error.HTTPError(url, status, "error", _headers(headers or {}), io.BytesIO(body))

    def http(self, req, timeout=None) -> _Resp:
        url = req.full_url
        assert url.startswith(self.base), url
        parsed = urllib.parse.urlsplit(url[len(self.base):])
        m = _PATH.match(parsed.path)
        if not m:
            raise self._error(url, 404)
        room = urllib.parse.unquote(m.group(1))
        method = req.get_method()
        op = "members" if m.group(2) == "members" else ("list" if method == "GET" else
                                                        ("thread" if m.group(3) else "post"))
        self.calls.append((op, room))
        if req.get_header("Authorization") != f"Bearer {self.token}":
            raise self._error(url, 401)
        if self._status.get(op):
            status, headers = self._status[op].pop(0)
            raise self._error(url, status, headers)
        q = dict(urllib.parse.parse_qsl(parsed.query))
        if op == "members":
            return self._json({"members": list(self.members_list), "responseMetaData": {"nextCursor": None}})
        if op == "list":
            return self._list(room, q)
        raw = json.loads((req.data or b"{}").decode("utf-8")).get("content", "")
        self.received.append(raw)
        if not raw.strip():
            raise self._error(url, 400)
        content = re.sub(r"<@([^>]+)>", r"@이름\1", raw)
        content = content.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        target = room if op == "post" else self._thread(int(m.group(3)))
        if target not in self.rooms:
            raise self._error(url, 404)
        msg = self._add(target, content, self.post_sender, None)
        if self._drop.get(op):
            self._drop[op] -= 1
            raise urllib.error.URLError(ConnectionResetError("reset"))
        return self._json(self._public(msg), status=201)

    def _public(self, m: dict) -> dict:
        return {k: v for k, v in m.items() if not k.startswith("_")}

    def _json(self, obj: dict, status: int = 200) -> _Resp:
        return _Resp(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                     {"Content-Type": "application/json", "ratelimit-remaining": "150", "ratelimit-reset": "30"},
                     status)

    def _list(self, room: str, q: dict) -> _Resp:
        if room in self.forbidden:
            raise self._error("x", 403)
        if room not in self.rooms:
            raise self._error("x", 404)
        count = int(q.get("count", "100"))
        if q.get("cursor"):
            base_sec, offset = (int(x) for x in q["cursor"].split(":"))
        else:
            bt = q.get("baseTime")
            base_sec = int(datetime.fromisoformat(bt).timestamp()) if bt else 0
            offset = 0
        seen = self.now() - self.list_delay
        msgs = sorted((m for m in self.rooms[room] if m["_sec"] >= base_sec and m["_at"] <= seen),
                      key=lambda m: (m["_sec"], int(m["messageId"])))
        page = msgs[offset:offset + count]
        nxt = f"{base_sec}:{offset + count}" if offset + count < len(msgs) else None
        return self._json({"messages": [self._public(m) for m in page], "responseMetaData": {"nextCursor": nxt}})
