"""Slack 메신저 (D75, D89): 표준 라이브러리 urllib로 Slack Web API를 부른다.

루틴은 pydeps 없이 이 모듈로 보고·질문을 보낸다. slack_sdk는 봇(sb.bot)의 Socket Mode에서만 쓴다.

설정(config.json의 messenger):
    {"type": "slack", "user": "U…", "channel": null}
- user: 답장·버튼을 받아들일 Slack 사용자 ID(보고를 받는 사람).
- channel: null이면 봇과 user의 DM을 conversations.open으로 연다(결정 Q1). 채널 ID를 주면 그 채널.

토큰은 Keychain에서만 읽는다(D31): 서비스 dev.second-brain.<purpose>.slack-bot / slack-app, 계정 second-brain.
토큰은 로그·예외 문구·repr에 넣지 않는다.
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from sb.config import Config
from sb.messenger import MessengerError, Question

API_BASE = "https://slack.com/api/"
KEYCHAIN_ACCOUNT = "second-brain"
SECURITY = "/usr/bin/security"
HTTP_TIMEOUT = 30.0
MAX_RETRY_AFTER = 30.0
ACTION_PREFIX = "sbq:"


class SlackError(MessengerError):
    """Slack 호출 실패. error는 Slack의 error 코드, 또는 "http-<code>"·"network"·"ratelimited"·"no-token"."""

    def __init__(self, method: str, error: str, detail: str = ""):
        self.method = method
        self.error = error
        super().__init__(f"Slack {method}: {error}" + (f" ({detail})" if detail else ""))

    @property
    def transient(self) -> bool:
        """잠시 뒤 다시 하면 될 수 있는 오류(네트워크, 한도, Slack 서버 쪽). 나머지(thread_not_found,
        missing_scope, invalid_auth 등)는 다시 해도 같다 (리뷰 2-2)."""
        return self.error in TRANSIENT_ERRORS or self.error.startswith("http-5")


TRANSIENT_ERRORS = frozenset({"network", "ratelimited", "internal_error", "fatal_error", "service_unavailable",
                              "request_timeout", "team_added_to_org"})


def bot_service(purpose: str) -> str:
    return f"dev.second-brain.{purpose}.slack-bot"


def app_service(purpose: str) -> str:
    return f"dev.second-brain.{purpose}.slack-app"


def read_token(service: str, run: Callable = subprocess.run) -> str:
    """Keychain에서 토큰을 읽는다. 없거나 읽지 못하면 SlackError(error="no-token")."""
    try:
        proc = run([SECURITY, "find-generic-password", "-a", KEYCHAIN_ACCOUNT, "-s", service, "-w"],
                   capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        raise SlackError("keychain", "no-token", f"{service}를 읽지 못함: {type(e).__name__}") from e
    token = (proc.stdout or "").strip() if proc.returncode == 0 else ""
    if not token:
        raise SlackError("keychain", "no-token", f"Keychain에 {service}(계정 {KEYCHAIN_ACCOUNT})가 없음")
    return token


def _form_value(v: object) -> str:
    if isinstance(v, (list, dict)):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


class SlackApi:
    """Web API 호출. 실패는 모두 SlackError(MessengerError)다."""

    def __init__(self, token: str, opener: Callable = urllib.request.urlopen,
                 sleep: Callable[[float], None] = time.sleep, timeout: float = HTTP_TIMEOUT):
        self._token = token
        self._opener = opener
        self._sleep = sleep
        self._timeout = timeout

    def __repr__(self) -> str:
        return "SlackApi(<token>)"

    def _open(self, what: str, req: urllib.request.Request) -> Tuple[bytes, dict]:
        """요청을 보내고 (본문 바이트, 헤더)를 돌려준다. 본문 형식은 보지 않는다(부르는 쪽이 정함).
        429는 Retry-After가 짧으면 한 번만 다시 보낸다. 2xx가 아니면 SlackError."""
        for attempt in (1, 2):
            try:
                with self._opener(req, timeout=self._timeout) as resp:
                    raw = resp.read()
                    headers = {str(k).lower(): v for k, v in dict(resp.headers or {}).items()}
                return raw, headers
            except urllib.error.HTTPError as e:
                try:
                    code, retry = e.code, (e.headers or {}).get("Retry-After")
                finally:
                    e.close()
                if code == 429:
                    try:
                        wait = float(retry) if retry is not None else MAX_RETRY_AFTER + 1
                    except ValueError:
                        wait = MAX_RETRY_AFTER + 1
                    if attempt == 1 and wait <= MAX_RETRY_AFTER:
                        self._sleep(wait)
                        continue
                    raise SlackError(what, "ratelimited", f"Retry-After {retry}") from None
                raise SlackError(what, f"http-{code}") from None
            except (urllib.error.URLError, OSError) as e:  # TimeoutError·socket.timeout 포함
                raise SlackError(what, "network", type(e).__name__) from None
        raise SlackError(what, "ratelimited")  # pragma: no cover - 위 반복에서 끝난다

    def _api(self, method: str, params: dict) -> Tuple[dict, dict]:
        """Web API 호출 하나. 보내는 형식은 메서드와 상관없이 form 하나다(리뷰 1-1·2):
        Slack의 모든 Web API 메서드가 form을 받지만, JSON 본문은 쓰기 메서드 일부만 받고 읽기 메서드
        (conversations.replies, auth.test 등)와 파일 업로드 메서드는 받지 않는다. 목록·객체 값(blocks, files)은
        JSON 글로 넣는다. 응답은 늘 JSON이다."""
        params = {k: v for k, v in params.items() if v is not None}
        data = urllib.parse.urlencode({k: _form_value(v) for k, v in params.items()}).encode("utf-8")
        req = urllib.request.Request(API_BASE + method, data=data, method="POST", headers={
            "Authorization": f"Bearer {self._token}", "Content-Type": "application/x-www-form-urlencoded"})
        raw, headers = self._open(method, req)
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except (ValueError, UnicodeDecodeError):
            raise SlackError(method, "bad-response") from None
        body = body if isinstance(body, dict) else {}
        if not body.get("ok"):
            raise SlackError(method, str(body.get("error") or "not-ok"))
        return body, headers

    def call(self, method: str, **params) -> dict:
        """POST https://slack.com/api/<method> (form). ok가 아니면 SlackError."""
        return self._api(method, params)[0]

    def scopes(self) -> set:
        """auth.test 응답 헤더 x-oauth-scopes의 bot scope 집합 (doctor용)."""
        _, headers = self._api("auth.test", {})
        return {s.strip() for s in str(headers.get("x-oauth-scopes", "")).split(",") if s.strip()}

    def upload(self, url: str, data: bytes) -> None:
        """files.getUploadURLExternal이 준 주소에 바이트를 올린다(토큰 없이). 이 주소는 Web API가 아니라
        JSON이 아닌 글(예: "OK - 812")로 답하므로 HTTP 상태(2xx)로만 성공을 본다 (리뷰 1-1)."""
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
        self._open("files.upload", req)


# ---- Block Kit 질문 ----

def question_blocks(q: Question) -> List[dict]:
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": q.text}},
        {"type": "actions", "block_id": f"{ACTION_PREFIX}{q.qid}",
         "elements": [{"type": "button", "action_id": f"sbq-{i}", "value": value,
                       "text": {"type": "plain_text", "text": label}}
                      for i, (value, label) in enumerate(q.options)]},
    ]


def parse_action(payload: dict) -> Optional[Tuple[str, str]]:
    """block_actions payload에서 (qid, value). 우리 버튼이 아니면 None."""
    if not isinstance(payload, dict) or payload.get("type") != "block_actions":
        return None
    actions = payload.get("actions") or []
    if not actions or not isinstance(actions[0], dict):
        return None
    block_id = str(actions[0].get("block_id") or "")
    if not block_id.startswith(ACTION_PREFIX) or len(block_id) == len(ACTION_PREFIX):
        return None
    return block_id[len(ACTION_PREFIX):], str(actions[0].get("value") or "")


# ---- 메신저 ----

class SlackMessenger:
    def __init__(self, cfg: Config, api: Optional[SlackApi] = None, token_reader: Optional[Callable] = None):
        conf = cfg.messenger or {}
        user = conf.get("user")
        if not isinstance(user, str) or not user.strip():
            raise MessengerError("messenger.user(Slack 사용자 ID)가 없음")
        channel = conf.get("channel")
        if channel is not None and (not isinstance(channel, str) or not channel.strip()):
            raise MessengerError(f"messenger.channel은 null 또는 채널 ID여야 함: {channel!r}")
        self.cfg = cfg
        self.user = user.strip()
        self._channel: Optional[str] = channel.strip() if channel else None
        if api is None:
            reader = token_reader or read_token
            api = SlackApi(reader(bot_service(cfg.purpose)))
        self.api = api

    def channel(self) -> str:
        if self._channel is None:
            res = self.api.call("conversations.open", users=self.user)
            self._channel = str((res.get("channel") or {}).get("id") or "")
            if not self._channel:
                raise SlackError("conversations.open", "no-channel")
        return self._channel

    def send_text(self, text: str, thread: Optional[str] = None) -> str:
        res = self.api.call("chat.postMessage", channel=self.channel(), text=text, thread_ts=thread,
                            unfurl_links=False, unfurl_media=False)
        return str(res.get("ts") or "")

    def send_file(self, path: Path, comment: str = "", thread: Optional[str] = None) -> str:
        path = Path(path)
        try:
            data = path.read_bytes()
        except OSError as e:
            raise MessengerError(f"보낼 파일을 읽지 못함: {path.name} ({type(e).__name__})") from e
        channel = self.channel()
        res = self.api.call("files.getUploadURLExternal", filename=path.name, length=len(data))
        file_id, url = str(res.get("file_id") or ""), str(res.get("upload_url") or "")
        if not file_id or not url:
            raise SlackError("files.getUploadURLExternal", "no-upload-url")
        self.api.upload(url, data)
        self.api.call("files.completeUploadExternal", files=[{"id": file_id, "title": path.name}],
                      channel_id=channel, thread_ts=thread, initial_comment=comment or None)
        return f"file:{file_id}"

    def ask(self, q: Question, thread: Optional[str] = None) -> str:
        res = self.api.call("chat.postMessage", channel=self.channel(), text=q.text, thread_ts=thread,
                            blocks=question_blocks(q))
        return str(res.get("ts") or "")
