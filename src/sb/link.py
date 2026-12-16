"""메신저 연결부 (설계 6.8): 답장 처리의 공통 흐름(sb.bot)이 메신저마다 다르게 하는 일만 여기로 뺀다.

| 일 | Slack | Works |
| 처리 표시(내 것인가) | 👀 reactions.add, already_reacted면 남의 것 | 처리 중 글 + 다시 읽어 가장 앞선 것인지 |
| 처리 표시 떼기 | 👀 reactions.remove | 하지 않음 |
| 완료 표시 + 되짚기 | ✅ + chat.postMessage | 반영함 줄 붙은 되짚기 글 |
| 처리할 답장 | conversations.replies + ✅ 없는 것 | 스레드 방 읽기 + 완료 줄 없는 것 |

claim_when: early(Slack)는 맨 먼저 표시를 달고, late(Works)는 막힐 수 있는 것을 다 지난 뒤 LLM 직전에 단다.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, List, Optional

try:
    from typing import Protocol
except ImportError:  # pragma: no cover - 3.8+에는 있다
    Protocol = object  # type: ignore

EYES = "eyes"
CHECK = "white_check_mark"
REPLY_SUBTYPES = ("thread_broadcast",)  # "채널(DM)에도 보내기"로 단 답장. message_changed·deleted 등은 무시 (리뷰 1-5)


class ClaimBusy(Exception):
    """다른 기기의 살아 있는 처리 표시가 먼저 있음. 답장은 남기고(skipped-busy) 다음 훑기가 다시 한다."""


@dataclass
class Reply:
    channel: str
    thread_ts: str
    ts: str
    user: str
    text: str


class Link(Protocol):
    claim_when: str

    def claim(self, reply: Reply) -> bool: ...

    def unclaim(self, reply: Reply) -> None: ...

    def finish(self, reply: Reply, text: str, *, repaired: bool) -> None: ...

    def notice(self, reply: Reply, text: str) -> None: ...

    def pending(self, parent_ref: str) -> List[Reply]: ...


# ---- Slack ----

def user_reply(msg: dict, channel: str, user: str) -> Optional[Reply]:
    """메시지 하나가 처리할 답장인지: 스레드 안 답장(부모 아님), 설정 사용자, 봇 글 아님, subtype은
    REPLY_SUBTYPES만. 실시간 이벤트(reply_from_event)와 훑기(pending_replies)가 같이 쓴다."""
    thread_ts, ts = msg.get("thread_ts"), msg.get("ts")
    if not thread_ts or not ts or thread_ts == ts:
        return None
    if msg.get("user") != user or msg.get("bot_id"):
        return None
    if msg.get("subtype") and msg.get("subtype") not in REPLY_SUBTYPES:
        return None
    return Reply(channel, str(thread_ts), str(ts), user, str(msg.get("text") or ""))


def _has_bot_check(msg: dict, bot_user_id: str) -> bool:
    for r in msg.get("reactions") or []:
        if r.get("name") == CHECK and bot_user_id in (r.get("users") or []):
            return True
    return False


def pending_replies(messages: List[dict], channel: str, user: str, bot_user_id: str) -> List[Reply]:
    """✅(봇)가 없는 사용자 답장."""
    out = []
    for m in messages:
        reply = user_reply(m, channel, user)
        if reply is not None and not _has_bot_check(m, bot_user_id):
            out.append(reply)
    return out


class SlackLink:
    claim_when = "early"

    def __init__(self, api, user: Optional[str] = None, log: Optional[Callable[[str], None]] = None,
                 channel: Optional[str] = None):
        self.api = api
        self.user = user
        self.channel = channel
        self.log = log or (lambda s: None)
        self._bot_user_id: Optional[str] = None

    def _react(self, reply: Reply, name: str) -> bool:
        """반응을 단다. 이미 달려 있으면 False."""
        from sb.messenger.slack import SlackError
        try:
            self.api.call("reactions.add", channel=reply.channel, timestamp=reply.ts, name=name)
            return True
        except SlackError as e:
            if e.error == "already_reacted":
                return False
            raise

    def _unreact(self, reply: Reply, name: str) -> None:
        from sb.messenger.slack import SlackError
        try:
            self.api.call("reactions.remove", channel=reply.channel, timestamp=reply.ts, name=name)
        except SlackError as e:
            if e.error != "no_reaction":
                self.log(f"반응을 떼지 못함 ({reply.ts} {name}): {e}")

    def claim(self, reply: Reply) -> bool:
        return self._react(reply, EYES)

    def unclaim(self, reply: Reply) -> None:
        self._unreact(reply, EYES)

    def finish(self, reply: Reply, text: str, *, repaired: bool) -> None:
        """✅를 달고 👀를 뗀 뒤 되짚는 답. ✅가 이미 있었으면(앞에서 끝까지 했음) 답을 다시 하지 않는다."""
        fresh = self._react(reply, CHECK)
        self._unreact(reply, EYES)
        if fresh:
            self.api.call("chat.postMessage", channel=reply.channel, thread_ts=reply.thread_ts, text=text)

    def notice(self, reply: Reply, text: str) -> None:
        from sb.messenger.slack import SlackError
        try:
            self.api.call("chat.postMessage", channel=reply.channel, thread_ts=reply.thread_ts, text=text)
        except SlackError as e:
            self.log(f"안내를 보내지 못함: {e}")

    def _replies(self, ts: str) -> List[dict]:
        out: List[dict] = []
        cursor = None
        while True:
            res = self.api.call("conversations.replies", channel=self.channel, ts=ts, cursor=cursor, limit=200)
            out += list(res.get("messages") or [])
            cursor = (res.get("response_metadata") or {}).get("next_cursor")
            if not res.get("has_more") or not cursor:
                return out

    def begin_sweep(self) -> None:
        """훑기 앞에 봇 사용자 ID를 한 번 읽는다(✅가 봇 것인지 본다)."""
        self._bot_user_id = str(self.api.call("auth.test").get("user_id") or "")

    def pending(self, parent_ref: str) -> List[Reply]:
        if self._bot_user_id is None:
            self.begin_sweep()
        return pending_replies(self._replies(parent_ref), str(self.channel), str(self.user), str(self._bot_user_id))
