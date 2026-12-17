"""NAVER WORKS 사용자 API 클라이언트 (설계 6.2): PAT로 방 메시지 목록·채널 글·스레드 답글·참여자 목록만 부른다.

- 호출 상한: 프로세스마다 60초 이동 창 PER_WINDOW회. 기다리지 않는 읽기(폴링)는 SEND_RESERVE회를 남긴다.
- 429: max(Retry-After, ratelimit-reset, 1초) 동안 이 프로세스의 모든 호출을 멈추고, 풀리면 바로 다시 한다.
- 결과: 성공이면 응답 JSON, 실패면 WorksError(sent: no = 확실히 안 감, maybe = 결과 불명).
- 토큰은 Keychain에서만 읽고 로그·예외 문구·repr에 넣지 않는다. 로그에는 호출 종류·상태 코드·걸린 시간·남은 한도만.
- 고장(401·403·토큰 없음·다른 계정)은 on_fault(err), 성공은 on_fault(None)으로 알린다(설계 6.10).
- 고장 뒤 물러나기: 토큰 전체 고장(401·토큰 없음, HOLD_KINDS)이 나면 FAULT_BACKOFF초(이어질 때마다 두 배, 최대
  FAULT_BACKOFF_MAX초) 동안 이 프로세스의 호출은 HTTP·Keychain 없이 같은 고장을 낸다. 끝나면 토큰을 다시 읽어 한 번 해 보고,
  성공하면 처음으로 돌아간다. 403(scope)은 그 방만의 문제일 수 있어 물러나지 않는다(방은 폴러가 따로 쉬게 한다).
- 어떤 고장이든 토큰 캐시를 비운다: 사용자가 Keychain의 토큰을 고치면 다음 호출이 새 토큰을 읽는다.
"""
from __future__ import annotations

import http.client
import json
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from sb.config import SB_HOME, Config
from sb.messenger import MessengerError

KEYCHAIN_ACCOUNT = "second-brain"
SECURITY = "/usr/bin/security"
HTTP_TIMEOUT = 10.0
MAX_BODY = 4 * 1024 * 1024
WINDOW = 60.0
PER_WINDOW = 20
SEND_RESERVE = 2
MAX_TRIES = 6
FAULT_FILE = "works-fault.json"
FAULT_BACKOFF = 60.0
FAULT_BACKOFF_MAX = 600.0

TRANSIENT_KINDS = frozenset({"ratelimited", "server", "network", "budget"})
FAULT_KINDS = frozenset({"auth", "scope", "no-token", "wrong-sender"})
HOLD_KINDS = frozenset({"auth", "no-token"})  # 토큰 전체가 안 되는 고장만 프로세스 전체를 물러나게 한다


class WorksError(MessengerError):
    """Works 호출 실패. 문구에 토큰·본문·방 ID를 넣지 않는다."""

    def __init__(self, op: str, kind: str, status: Optional[int] = None, sent: str = "no",
                 retry_after: Optional[float] = None):
        self.op = op
        self.kind = kind
        self.status = status
        self.sent = sent
        self.retry_after = retry_after
        super().__init__(f"Works {op}: {kind}" + (f" (HTTP {status})" if status else ""))

    @property
    def transient(self) -> bool:
        return self.kind in TRANSIENT_KINDS

    @property
    def fault(self) -> bool:
        return self.kind in FAULT_KINDS


def works_service(purpose: str) -> str:
    return f"dev.second-brain.{purpose}.works-msg"


def read_token(service: str, run: Callable = subprocess.run) -> str:
    try:
        proc = run([SECURITY, "find-generic-password", "-a", KEYCHAIN_ACCOUNT, "-s", service, "-w"],
                   capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        raise WorksError("keychain", "no-token") from None
    token = (proc.stdout or "").strip() if proc.returncode == 0 else ""
    if not token:
        raise WorksError("keychain", "no-token")
    return token


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - 따라가지 않는다
        return None


def _default_opener() -> Callable:
    return urllib.request.build_opener(_NoRedirect()).open


def _kind_of(status: int) -> str:
    if status == 401:
        return "auth"
    if status == 403:
        return "scope"
    if status in (404, 410):
        return "gone"
    if status == 429:
        return "ratelimited"
    if status >= 500:
        return "server"
    return "rejected"


def _num(v: object) -> Optional[float]:
    try:
        return float(v) if v is not None else None  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


class WorksApi:
    def __init__(self, base: str, token_reader: Callable[[], str], *, opener: Optional[Callable] = None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 log: Optional[Callable[[str], None]] = None,
                 on_fault: Optional[Callable[[Optional[WorksError]], None]] = None):
        self._base = base if base.endswith("/") else base + "/"
        self._token_reader = token_reader
        self._token: Optional[str] = None
        self._opener = opener or _default_opener()
        self._clock = clock
        self._sleep = sleep
        self._log = log
        self._on_fault = on_fault
        self._calls: deque = deque()
        self._paused_until = 0.0
        self._mutex = threading.Lock()  # 봇은 폴링(주 스레드)과 처리(작업 스레드)가 같은 창을 쓴다
        self._clean = False
        self._held: Optional[WorksError] = None  # 물러난 동안 낼 고장
        self._held_until = 0.0
        self._backoff = FAULT_BACKOFF

    def __repr__(self) -> str:
        return "WorksApi(<token>)"

    # ---- 상한 ----

    def _used(self, now: float) -> int:
        while self._calls and now - self._calls[0] >= WINDOW:
            self._calls.popleft()
        return len(self._calls)

    def _slot(self, op: str, send: bool, wait: bool) -> None:
        cap = PER_WINDOW if send else PER_WINDOW - SEND_RESERVE
        while True:
            with self._mutex:
                now = self._clock()
                if now < self._paused_until:
                    pause = self._paused_until - now
                elif self._used(now) < cap:
                    self._calls.append(now)
                    return
                else:
                    pause = max(0.01, WINDOW - (now - self._calls[0]))
            if not wait:
                raise WorksError(op, "budget")
            self._sleep(pause)

    # ---- 호출 ----

    def _check_held(self, op: str) -> None:
        with self._mutex:
            held = self._held if self._clock() < self._held_until else None
        if held is not None:
            raise WorksError(op, held.kind, held.status, "no")

    def _fault(self, err: Optional[WorksError]) -> None:
        """고장이면 늘 알리고 물러난다. 성공은 이 프로세스의 첫 성공과 고장 뒤 첫 성공만 알린다(앞 프로세스의 기록도 지운다)."""
        with self._mutex:
            if err is None:
                self._held, self._backoff = None, FAULT_BACKOFF
            else:
                self._token = None  # 고친 토큰을 재시작 없이 읽는다 (리뷰 12-17 #2)
                if err.kind in HOLD_KINDS:
                    self._held, self._held_until = err, self._clock() + self._backoff
                    self._backoff = min(self._backoff * 2, FAULT_BACKOFF_MAX)
        if self._on_fault is None or (err is None and self._clean):
            return
        try:
            self._on_fault(err)
        except Exception:
            pass
        self._clean = err is None

    def _token_value(self, op: str) -> str:
        if self._token is None:
            try:
                self._token = self._token_reader()
            except WorksError as e:
                self._fault(e)
                raise
        return self._token

    def _request(self, op: str, method: str, path: str, *, query: Optional[dict] = None,
                 body: Optional[dict] = None, wait: bool = True) -> dict:
        send = method == "POST"
        reread = False
        for _ in range(MAX_TRIES):
            self._check_held(op)
            self._slot(op, send, wait)
            token = self._token_value(op)
            url = self._base + path + ("?" + urllib.parse.urlencode(query, quote_via=urllib.parse.quote)
                                       if query else "")
            headers = {"Authorization": f"Bearer {token}"}
            data = None
            if body is not None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            t0 = time.monotonic()
            try:
                with self._opener(req, timeout=HTTP_TIMEOUT) as resp:
                    raw = resp.read(MAX_BODY + 1)
                    rheaders = {str(k).lower(): v for k, v in dict(resp.headers or {}).items()}
                    status = int(getattr(resp, "status", 200) or 200)
            except urllib.error.HTTPError as e:
                try:
                    status = e.code
                    hdrs = e.headers
                    retry = max(_num(hdrs.get("Retry-After") if hdrs else None) or 0,
                                _num(hdrs.get("ratelimit-reset") if hdrs else None) or 0, 1.0)
                finally:
                    e.close()
                self._note(op, status, t0, None)
                if status == 401 and not reread:
                    reread = True
                    self._token = None
                    continue
                if status == 429:
                    self._paused_until = self._clock() + retry
                    if wait:
                        continue
                    raise WorksError(op, "ratelimited", 429, "no", retry) from None
                kind = _kind_of(status)
                err = WorksError(op, kind, status, "maybe" if send and kind == "server" else "no")
                if err.fault:
                    self._fault(err)
                raise err from None
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                reason = getattr(e, "reason", e)
                refused = isinstance(reason, (ConnectionRefusedError,)) or "gaierror" in type(reason).__name__
                self._note(op, None, t0, None)
                raise WorksError(op, "network", None, "maybe" if send and not refused else "no") from None
            self._note(op, status, t0, rheaders.get("ratelimit-remaining"))
            if len(raw) > MAX_BODY:
                raise WorksError(op, "bad-response", status, "maybe" if send else "no")
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else {}
            except (ValueError, UnicodeDecodeError):
                raise WorksError(op, "bad-response", status, "maybe" if send else "no") from None
            if not isinstance(parsed, dict):
                raise WorksError(op, "bad-response", status, "maybe" if send else "no")
            self._fault(None)
            return parsed
        raise WorksError(op, "ratelimited", 429, "no")

    def _note(self, op: str, status: Optional[int], t0: float, remaining: object) -> None:
        if self._log is None:
            return
        ms = int((time.monotonic() - t0) * 1000)
        self._log(f"works {op} {status if status is not None else 'network'} {ms}ms"
                  + (f" remaining={remaining}" if remaining is not None else ""))

    @staticmethod
    def _room(room: str) -> str:
        return urllib.parse.quote(room, safe="")

    def list(self, room: str, *, base_sec: Optional[int] = None, cursor: Optional[str] = None, count: int = 100,
             wait: bool = True) -> Tuple[List[dict], Optional[str]]:
        from sb.messenger.works_msg import base_time
        query = {"orderBy": "createdTime asc", "count": str(int(count))}
        if cursor:
            query["cursor"] = cursor
        elif base_sec is not None:
            query["baseTime"] = base_time(int(base_sec))
        res = self._request("list", "GET", f"users/me/channels/{self._room(room)}/messages", query=query, wait=wait)
        msgs = res.get("messages")
        nxt = (res.get("responseMetaData") or {}).get("nextCursor") if isinstance(res.get("responseMetaData"),
                                                                               dict) else None
        return ([m for m in msgs if isinstance(m, dict)] if isinstance(msgs, list) else [],
                str(nxt) if nxt else None)

    def post(self, channel: str, content: str) -> dict:
        return self._request("post", "POST", f"users/me/channels/{self._room(channel)}/messages",
                             body={"content": content})

    def reply(self, channel: str, parent_id: int, content: str) -> dict:
        return self._request("thread", "POST",
                             f"users/me/channels/{self._room(channel)}/messages/{int(parent_id)}/thread",
                             body={"content": content})

    def members(self, channel: str) -> List[dict]:
        out: List[dict] = []
        cursor: Optional[str] = None
        for _ in range(50):
            res = self._request("members", "GET", f"users/me/channels/{self._room(channel)}/members",
                                query={"cursor": cursor} if cursor else None)
            out += [m for m in res.get("members") or [] if isinstance(m, dict)]
            meta = res.get("responseMetaData") if isinstance(res.get("responseMetaData"), dict) else {}
            cursor = meta.get("nextCursor")
            if not cursor:
                break
        return out


# ---- 고장 기록 (기기 로컬, 설계 6.10) ----

def _fault_path(cfg: Config, sb_home: Path) -> Path:
    from sb.state import local_dir
    return local_dir(cfg, sb_home) / FAULT_FILE


def record_fault(cfg: Config, err: WorksError, now: datetime, sb_home: Path = SB_HOME) -> None:
    from sb.fsio import atomic_write_text
    prev = read_fault(cfg, sb_home) or {}
    data = {"kind": err.kind, "status": err.status, "first": prev.get("first") or now.isoformat(),
            "last": now.isoformat()}
    try:
        atomic_write_text(_fault_path(cfg, sb_home), json.dumps(data, ensure_ascii=False) + "\n")
    except OSError:
        pass


def clear_fault(cfg: Config, sb_home: Path = SB_HOME) -> None:
    try:
        _fault_path(cfg, sb_home).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass


def read_fault(cfg: Config, sb_home: Path = SB_HOME) -> Optional[dict]:
    try:
        data = json.loads(_fault_path(cfg, sb_home).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def fault_warning(cfg: Config, sb_home: Path = SB_HOME) -> Optional[str]:
    f = read_fault(cfg, sb_home)
    if not f:
        return None
    what = f.get("kind") or f.get("status") or "알 수 없음"
    since = ""
    try:
        d = datetime.fromisoformat(str(f.get("first")))
        since = f", {d.month}/{d.day}부터"
    except (TypeError, ValueError):
        pass
    return f"second-brain: Works 메신저가 끊겼습니다({what}{since}). sb bot doctor로 확인하세요."
