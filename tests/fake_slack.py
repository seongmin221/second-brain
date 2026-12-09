"""가짜 Slack. urllib.request.urlopen 자리에 들어가는 HTTP 대역이다 (리뷰 1-1·2).

테스트는 진짜 SlackApi를 이 대역 위에서 쓴다(`fake.api`). 그래서 보내는 형식(form/JSON)과 응답 형식(JSON/글)을
실제 Slack처럼 검사한다.
- Web API(https://slack.com/api/<method>): Bearer 토큰이 없으면 not_authed. form은 모든 메서드가 받는다.
  JSON 본문은 JSON_REJECTED 메서드(읽기·파일 업로드)가 받지 않는다 — 실제 Slack은 본문을 읽지 않아 인자가 빠진
  것으로 보므로 여기서는 invalid_arguments로 답한다.
- 업로드 주소(files.getUploadURLExternal이 준 것): JSON이 아니라 "OK - <바이트 수>" 글로 답한다.
- auth.test는 x-oauth-scopes 응답 헤더를 준다.

메시지·스레드 답장·반응은 메모리에 둔다. 반응은 토큰 하나(봇 사용자 UBOT)의 것으로 본다: 같은 봇 토큰을 쓰는
두 기기의 봇이 같은 반응을 달면 두 번째는 already_reacted다(D86).
"""
from __future__ import annotations

import copy
import json
import urllib.parse
from typing import Dict, List, Optional

from sb.messenger.slack import SlackApi

BOT_USER = "UBOT"
ME = "UME"
DM = "DDM1"
ALL_SCOPES = {"chat:write", "files:write", "reactions:read", "reactions:write", "im:history", "im:write"}
API = "https://slack.com/api/"
UPLOAD = "https://files.example.invalid/"
# JSON 본문을 받지 않는 메서드: 읽기 메서드와 파일 업로드 메서드
JSON_REJECTED = {"auth.test", "conversations.replies", "conversations.history", "reactions.get",
                 "files.getUploadURLExternal", "files.completeUploadExternal"}
_JSON_FIELDS = ("blocks", "files")  # form 안의 JSON 글 값
_INT_FIELDS = ("limit", "length")


class _Resp:
    def __init__(self, body: bytes, headers: dict, status: int = 200):
        self._body = body
        self.headers = headers
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _json(obj: dict, headers: Optional[dict] = None) -> _Resp:
    return _Resp(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                 {"Content-Type": "application/json; charset=utf-8", **(headers or {})})


class _Error(Exception):
    def __init__(self, error: str):
        self.error = error


class FakeSlack:
    def __init__(self, scopes=ALL_SCOPES, token: str = "xoxb-fake"):
        self.calls: List[tuple] = []
        self.messages: Dict[str, List[dict]] = {}
        self.uploads: List[tuple] = []
        self.files: Dict[str, dict] = {}
        self._ts = 1000
        self._fail: Dict[str, List[str]] = {}
        self._scopes = set(scopes)
        self.hooks: Dict[str, object] = {}  # method → 처리 전에 부를 함수(끊김 흉내)
        self.api = SlackApi(token, opener=self.http, sleep=lambda s: None)

    # ---- HTTP ----

    def http(self, req, timeout=None) -> _Resp:
        url = req.full_url
        if url.startswith(UPLOAD):
            fid = url[len(UPLOAD):]
            self.calls.append(("upload", {"file_id": fid, "length": len(req.data or b"")}))
            self.uploads.append((url, req.data))
            return _Resp(f"OK - {len(req.data or b'')}".encode(), {"Content-Type": "text/plain"})
        assert url.startswith(API), url
        method = url[len(API):]
        if not str(req.get_header("Authorization") or "").startswith("Bearer "):
            return _json({"ok": False, "error": "not_authed"})
        ctype = str(req.get_header("Content-type") or "")
        if ctype.startswith("application/json"):
            if method in JSON_REJECTED:
                self.calls.append((method, {"_json_body": True}))
                return _json({"ok": False, "error": "invalid_arguments"})
            params = json.loads((req.data or b"{}").decode("utf-8"))
        elif ctype.startswith("application/x-www-form-urlencoded"):
            params = dict(urllib.parse.parse_qsl((req.data or b"").decode("utf-8")))
            for k in _JSON_FIELDS:
                if k in params:
                    params[k] = json.loads(params[k])
            for k in _INT_FIELDS:
                if k in params:
                    params[k] = int(params[k])
        else:
            return _json({"ok": False, "error": "invalid_form_data"})
        self.calls.append((method, copy.deepcopy(params)))
        hook = self.hooks.get(method)
        if hook is not None:
            hook(params)
        if self._fail.get(method):
            return _json({"ok": False, "error": self._fail[method].pop(0)})
        fn = getattr(self, "_" + method.replace(".", "_"), None)
        if fn is None:
            return _json({"ok": False, "error": "unknown_method"})
        try:
            body = fn(**params)
        except _Error as e:
            return _json({"ok": False, "error": e.error})
        headers = {"x-oauth-scopes": ",".join(sorted(self._scopes))} if method == "auth.test" else None
        return _json(body, headers)

    # ---- 테스트 도우미 ----

    def next_ts(self) -> str:
        self._ts += 1
        return f"{self._ts}.000100"

    def fail_next(self, method: str, error: str) -> None:
        self._fail.setdefault(method, []).append(error)

    def post(self, channel: str, text: str, user: str = BOT_USER, thread_ts: Optional[str] = None, **extra) -> str:
        ts = self.next_ts()
        msg = {"type": "message", "ts": ts, "user": user, "text": text, **extra}
        if thread_ts:
            msg["thread_ts"] = thread_ts
        if user == BOT_USER:
            msg["bot_id"] = "BBOT"
        self.messages.setdefault(channel, []).append(msg)
        return ts

    def reply(self, channel: str, thread_ts: str, text: str, user: str = ME, **extra) -> str:
        """사용자가 스레드에 답장한다."""
        return self.post(channel, text, user=user, thread_ts=thread_ts, **extra)

    def find(self, channel: str, ts: str) -> dict:
        for m in self.messages.get(channel, []):
            if m["ts"] == ts:
                return m
        raise KeyError(ts)

    def reactions(self, channel: str, ts: str) -> Dict[str, List[str]]:
        return {r["name"]: list(r["users"]) for r in self.find(channel, ts).get("reactions", [])}

    def thread(self, channel: str, thread_ts: str) -> List[dict]:
        return [m for m in self.messages.get(channel, [])
                if m["ts"] == thread_ts or m.get("thread_ts") == thread_ts]

    def bot_replies(self, channel: str, thread_ts: str) -> List[str]:
        return [m["text"] for m in self.thread(channel, thread_ts)
                if m.get("user") == BOT_USER and m["ts"] != thread_ts]

    def methods(self) -> List[str]:
        return [c[0] for c in self.calls]

    # ---- 메서드 ----

    def _auth_test(self, **_) -> dict:
        return {"ok": True, "user_id": BOT_USER, "team": "fake", "team_id": "T1"}

    def _apps_connections_open(self, **_) -> dict:
        return {"ok": True, "url": "wss://example.invalid/"}

    def _conversations_open(self, users: str, **_) -> dict:
        return {"ok": True, "channel": {"id": DM}}

    def _chat_postMessage(self, channel: str, text: str = "", thread_ts: Optional[str] = None,
                          blocks=None, **_) -> dict:
        extra = {"blocks": blocks} if blocks else {}
        ts = self.post(channel, text, user=BOT_USER, thread_ts=thread_ts, **extra)
        return {"ok": True, "ts": ts, "channel": channel}

    def _chat_update(self, channel: str, ts: str, text: str = "", blocks=None, **_) -> dict:
        msg = self.find(channel, ts)
        msg["text"] = text
        msg["blocks"] = blocks or []
        return {"ok": True, "ts": ts, "channel": channel}

    def _reactions_add(self, channel: str, timestamp: str, name: str) -> dict:
        msg = self.find(channel, timestamp)
        for r in msg.setdefault("reactions", []):
            if r["name"] == name:
                if BOT_USER in r["users"]:
                    raise _Error("already_reacted")
                r["users"].append(BOT_USER)
                r["count"] = len(r["users"])
                return {"ok": True}
        msg["reactions"].append({"name": name, "users": [BOT_USER], "count": 1})
        return {"ok": True}

    def _reactions_remove(self, channel: str, timestamp: str, name: str) -> dict:
        msg = self.find(channel, timestamp)
        for r in msg.get("reactions", []):
            if r["name"] == name and BOT_USER in r["users"]:
                r["users"].remove(BOT_USER)
                r["count"] = len(r["users"])
                if not r["users"]:
                    msg["reactions"].remove(r)
                return {"ok": True}
        raise _Error("no_reaction")

    def _conversations_replies(self, channel: str, ts: str, cursor: Optional[str] = None,
                               limit: int = 200, **_) -> dict:
        msgs = self.thread(channel, ts)
        if not msgs:
            raise _Error("thread_not_found")
        start = int(cursor) if cursor else 0
        page = msgs[start:start + int(limit)]
        more = start + int(limit) < len(msgs)
        out = {"ok": True, "messages": copy.deepcopy(page), "has_more": more}
        if more:
            out["response_metadata"] = {"next_cursor": str(start + int(limit))}
        return out

    def _files_getUploadURLExternal(self, filename: str, length, **_) -> dict:
        fid = f"F{len(self.files) + 1}"
        self.files[fid] = {"filename": filename, "length": int(length)}
        return {"ok": True, "upload_url": f"{UPLOAD}{fid}", "file_id": fid}

    def _files_completeUploadExternal(self, files, channel_id: Optional[str] = None,
                                      thread_ts: Optional[str] = None, initial_comment: Optional[str] = None,
                                      **_) -> dict:
        for f in files:
            self.files[f["id"]].update({"channel": channel_id, "thread_ts": thread_ts, "comment": initial_comment})
        return {"ok": True, "files": [{"id": f["id"]} for f in files]}
