"""가짜 Slack Web API. sb.messenger.slack.SlackApi와 같은 꼴(call, upload, scopes)이다.

메시지·스레드 답장·반응을 메모리에 두고, 부른 순서를 calls에 남긴다. 네트워크를 쓰지 않는다.
반응은 토큰 하나(봇 사용자 UBOT)의 것으로 본다: 같은 봇 토큰을 쓰는 두 기기의 봇이 같은 반응을 달면
두 번째는 already_reacted다(D86).
"""
from __future__ import annotations

import copy
from typing import Dict, List, Optional

from sb.messenger.slack import SlackError

BOT_USER = "UBOT"
ME = "UME"
DM = "DDM1"
ALL_SCOPES = {"chat:write", "files:write", "reactions:read", "reactions:write", "im:history", "im:write"}


class FakeSlack:
    def __init__(self, scopes=ALL_SCOPES):
        self.calls: List[tuple] = []
        self.messages: Dict[str, List[dict]] = {}
        self.uploads: List[tuple] = []
        self.files: Dict[str, dict] = {}
        self._ts = 1000
        self._fail: Dict[str, List[str]] = {}
        self._scopes = set(scopes)
        self.hooks: Dict[str, object] = {}  # method → 부르기 전에 부를 함수(끊김 흉내)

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

    # ---- SlackApi 꼴 ----

    def scopes(self) -> set:
        self.calls.append(("auth.test(scopes)", {}))
        return set(self._scopes)

    def upload(self, url: str, data: bytes) -> None:
        self.calls.append(("upload", {"url": url, "length": len(data)}))
        self.uploads.append((url, data))

    def call(self, method: str, form: bool = False, **params) -> dict:
        params = {k: v for k, v in params.items() if v is not None}
        self.calls.append((method, copy.deepcopy(params)))
        hook = self.hooks.get(method)
        if hook is not None:
            hook(params)
        if self._fail.get(method):
            raise SlackError(method, self._fail[method].pop(0))
        fn = getattr(self, "_" + method.replace(".", "_"), None)
        if fn is None:
            raise SlackError(method, "unknown_method")
        return fn(**params)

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
                    raise SlackError("reactions.add", "already_reacted")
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
        raise SlackError("reactions.remove", "no_reaction")

    def _conversations_replies(self, channel: str, ts: str, cursor: Optional[str] = None,
                               limit: int = 200, **_) -> dict:
        msgs = self.thread(channel, ts)
        if not msgs:
            raise SlackError("conversations.replies", "thread_not_found")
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
        return {"ok": True, "upload_url": f"https://files.example.invalid/{fid}", "file_id": fid}

    def _files_completeUploadExternal(self, files, channel_id: Optional[str] = None,
                                      thread_ts: Optional[str] = None, initial_comment: Optional[str] = None,
                                      **_) -> dict:
        for f in files:
            self.files[f["id"]].update({"channel": channel_id, "thread_ts": thread_ts, "comment": initial_comment})
        return {"ok": True, "files": [{"id": f["id"]} for f in files]}
