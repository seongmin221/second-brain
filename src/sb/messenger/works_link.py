"""Works 연결부 (설계 6.5·6.6·6.7): 처리 표시·완료 표시·스레드 읽기와 30초 한 바퀴 폴링.

Works에는 반응이 없고 두 기기가 같은 보내는 계정을 쓰므로, 스레드 답글에 기기 이름과 답장 번호를 적어 표시한다.
- 처리 표시 `처리 중 · <기기> · <답장 번호>`(멘션 없음). LLM 직전에 달고(late), SETTLE 뒤 다시 읽어 살아 있는
  표시 중 가장 앞선 것(초, messageId)이 내 것일 때만 처리한다. 살아 있음 = 같은 번호의 완료 줄이 없고 STALE 안.
- 완료 줄: 되짚는 글의 마지막 줄 `반영함 · <답장 번호>`, 반영하지 않은 안내는 `확인함 · <답장 번호>`.
- Reply 칸: channel = 스레드 방, thread_ts = 원글 키, ts = 답장 키.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from sb.config import Config
from sb.link import ClaimBusy, Reply
from sb.messenger import MessengerError
from sb.messenger.works import WorksMessenger
from sb.messenger.works_msg import WMsg, parse_key, read_msg
from sb.report import thread_room_of

STALE = 600
SETTLE = 2.0
ROOM_PAGES = 20
PARENT_PAGES = 2
STATE_FILE = "works-cursors.json"
_MARKER = re.compile(r"^처리 중 · (.+) · (\d+)$")
_DONE = re.compile(r"(?:^|\n)(?:반영함|확인함) · (\d+)$")


def marker_text(device: str, reply_id: int) -> str:
    return f"처리 중 · {device} · {reply_id}"


def parse_marker(content: str) -> Optional[Tuple[str, int]]:
    m = _MARKER.match(content.strip())
    return (m.group(1), int(m.group(2))) if m else None


def parse_done(content: str) -> Optional[int]:
    m = _DONE.search(content.strip())
    return int(m.group(1)) if m else None


# ---- 기기 로컬 상태 (원글 → 방, 방 커서) ----

def _state_path(cfg: Config, sb_home: Path) -> Path:
    from sb.state import local_dir
    return local_dir(cfg, sb_home) / STATE_FILE


def load_state(cfg: Config, sb_home: Path) -> dict:
    try:
        data = json.loads(_state_path(cfg, sb_home).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("rooms", {})
    data.setdefault("cursors", {})
    return data


def save_state(cfg: Config, sb_home: Path, data: dict) -> None:
    from sb.fsio import atomic_write_text
    try:
        atomic_write_text(_state_path(cfg, sb_home), json.dumps(data, ensure_ascii=False) + "\n")
    except OSError:
        pass


class WorksLink:
    claim_when = "late"

    def __init__(self, messenger: WorksMessenger, cfg: Config, *, device: str,
                 sleep: Optional[Callable[[float], None]] = None, wallclock: Optional[Callable[[], float]] = None,
                 sb_home: Optional[Path] = None, log: Optional[Callable[[str], None]] = None):
        self.messenger = messenger
        self.cfg = cfg
        self.device = device
        self.sleep = sleep or messenger.sleep
        self.wallclock = wallclock or messenger.wallclock
        self.sb_home = Path(sb_home) if sb_home is not None else messenger.sb_home
        self.log = log or (lambda s: None)

    # ---- 읽기 ----

    def read_room(self, room: str, base_sec: int = 0, *, wait: bool = True, pages: int = ROOM_PAGES) -> List[WMsg]:
        out: List[WMsg] = []
        cursor: Optional[str] = None
        for _ in range(pages):
            msgs, cursor = (self.messenger.api.list(room, cursor=cursor, wait=wait) if cursor
                            else self.messenger.api.list(room, base_sec=base_sec, wait=wait))
            out += [w for w in (read_msg(m, room) for m in msgs) if w is not None]
            if not cursor:
                break
        return out

    def is_user_msg(self, w: WMsg) -> bool:
        return (w.sender_id == self.messenger.user and w.sender_type == "user"
                and (w.type or "NORMAL") == "NORMAL" and w.status != "RECALLED" and bool(w.content.strip()))

    def _ours(self, w: WMsg) -> bool:
        return w.sender_id == self.messenger.sender

    def done_ids(self, msgs: List[WMsg]) -> set:
        return {d for d in (parse_done(w.content) for w in msgs if self._ours(w)) if d is not None}

    def replies_in(self, msgs: List[WMsg], parent_key: str) -> List[Reply]:
        """완료 줄이 없는 사용자 글."""
        done = self.done_ids(msgs)
        return [Reply(w.room, parent_key, w.key, self.messenger.user, w.content)
                for w in msgs if self.is_user_msg(w) and w.id not in done]

    def room_of(self, parent_ref: str, *, lookup: bool = True) -> Optional[str]:
        """원글 키의 스레드 방: 메신저 → 보고 JSON → 로컬 → (lookup) 채널을 원글 시각부터 읽어 threadChannelId."""
        room = self.messenger.thread_room(parent_ref) or thread_room_of(self.cfg, parent_ref)
        state = None
        if not room:
            state = load_state(self.cfg, self.sb_home)
            room = state["rooms"].get(parent_ref)
        if room or not lookup:
            return room
        parsed = parse_key(parent_ref)
        if parsed is None or parsed[1] != self.messenger.channel():
            return None
        sec, _, mid = parsed
        for w in self.read_room(self.messenger.channel(), sec, pages=PARENT_PAGES):
            if w.id == mid:
                if w.thread_room:
                    self.remember_room(parent_ref, w.thread_room)
                return w.thread_room
            if w.sec > sec:
                break
        return None

    def remember_room(self, parent_ref: str, room: str) -> None:
        state = load_state(self.cfg, self.sb_home)
        if state["rooms"].get(parent_ref) != room:
            state["rooms"][parent_ref] = room
            save_state(self.cfg, self.sb_home, state)

    # ---- Link ----

    @staticmethod
    def _rid(reply: Reply) -> int:
        parsed = parse_key(reply.ts)
        if parsed is None:
            raise MessengerError("Works 답장 키가 아님")
        return parsed[2]

    def _live_markers(self, msgs: List[WMsg], rid: int) -> List[Tuple[int, int, str]]:
        now = self.wallclock()
        out = []
        for w in msgs:
            m = parse_marker(w.content) if self._ours(w) else None
            if m is not None and m[1] == rid and now - w.sec < STALE:
                out.append((w.sec, w.id, m[0]))
        return out

    def _thread_of(self, reply: Reply) -> List[WMsg]:
        return self.read_room(reply.channel, max(0, (parse_key(reply.ts) or (0,))[0]))

    def is_done(self, reply: Reply) -> bool:
        return self._rid(reply) in self.done_ids(self._thread_of(reply))

    def claim(self, reply: Reply) -> bool:
        """처리 표시를 단다. 완료 줄이 이미 있으면 False(할 일 없음).
        다른 기기의 살아 있는 표시가 내 표시보다 앞서면 ClaimBusy(다음 훑기가 다시 한다). 같은 기기의 앞 표시는
        내 것으로 본다(같은 기기 안은 lock이 차례를 정한다): 앞 시도가 끊겨도 이 기기가 이어서 한다."""
        rid = self._rid(reply)
        msgs = self._thread_of(reply)
        if rid in self.done_ids(msgs):
            return False
        if any(dev != self.device for _, _, dev in self._live_markers(msgs, rid)):
            self.log(f"답장 {rid}: 다른 기기의 처리 표시가 살아 있음")
            raise ClaimBusy(rid)
        mine = parse_key(self.messenger.post_in_thread(marker_text(self.device, rid), reply.thread_ts,
                                                       mention=False))
        if mine is None:  # pragma: no cover - post_in_thread는 늘 키를 준다
            return False
        self.sleep(SETTLE)
        msgs = self._thread_of(reply)
        if rid in self.done_ids(msgs):
            return False
        live = self._live_markers(msgs, rid)
        first_own = min([(s, i) for s, i, dev in live if dev == self.device] + [(mine[0], mine[2])])
        if any((s, i) < first_own for s, i, dev in live if dev != self.device):
            self.log(f"답장 {rid}: 다른 기기의 처리 표시가 먼저 있음")
            raise ClaimBusy(rid)
        return True

    def unclaim(self, reply: Reply) -> None:
        """Works 표시는 뗄 수 없다. 완료 줄이 없으면 STALE 뒤 다른 시도가 이어받는다."""

    def finish(self, reply: Reply, text: str, *, repaired: bool) -> None:
        """되짚는 글을 보낸다. repaired면 먼저 스레드를 읽어, 완료 줄이 있으면 그만두고, 나눠 보내다 끊긴 앞 조각이
        이미 있으면 남은 조각만 보낸다."""
        rid = self._rid(reply)
        body = f"{text}\n반영함 · {rid}"
        skip = 0
        if repaired:
            msgs = self.read_room(reply.channel, max(0, (parse_key(reply.ts) or (0,))[0]))
            if rid in self.done_ids(msgs):
                return
            skip = self._sent_prefix(msgs, reply, self.messenger.parts(body, mention=True))
        self.messenger.post_in_thread(body, reply.thread_ts, mention=True, skip=skip)

    def _sent_prefix(self, msgs: List[WMsg], reply: Reply, parts: List[str]) -> int:
        """답장 뒤 우리 글 가운데 앞 조각부터 차례로 이미 간 조각 수. 마지막 조각(완료 줄)은 세지 않는다."""
        from sb.messenger.works import body_of
        after = parse_key(reply.ts)
        bodies = [body_of(w.content, True) for w in sorted(msgs, key=lambda m: (m.sec, m.id))
                  if self._ours(w) and (after is None or (w.sec, w.id) > (after[0], after[2]))]
        n = 0
        for b in bodies:
            if n < len(parts) - 1 and b == parts[n]:
                n += 1
        return n

    def notice(self, reply: Reply, text: str) -> None:
        try:
            rid = self._rid(reply)
            self.messenger.post_in_thread(f"{text}\n확인함 · {rid}", reply.thread_ts, mention=True)
        except MessengerError as e:
            self.log(f"안내를 보내지 못함: {e}")

    def question_pending(self, q) -> List[Reply]:
        """질문 글 스레드의 완료 줄 없는 사용자 글. 방을 모르고 찾지도 못하면 []."""
        from sb.messenger import question_ref
        ref, room = question_ref(self.cfg, q.qid)
        if not ref:
            return []
        room = room or self.room_of(ref)
        if not room:
            return []
        parsed = parse_key(ref)
        return self.replies_in(self.read_room(room, parsed[0] if parsed else 0), ref)

    def pending(self, parent_ref: str) -> List[Reply]:
        room = self.room_of(parent_ref)
        if not room:
            return []
        parsed = parse_key(parent_ref)
        return self.replies_in(self.read_room(room, parsed[0] if parsed else 0), parent_ref)


def link_for(messenger, cfg: Config, *, device: Optional[str] = None,
             log: Optional[Callable[[str], None]] = None):
    """메신저에 맞는 연결부. 답장을 받지 않는 메신저(파일·없음)면 None."""
    from sb.link import SlackLink
    from sb.messenger.slack import SlackMessenger
    if isinstance(messenger, SlackMessenger):
        return SlackLink(messenger.api, messenger.user, log, None)
    if isinstance(messenger, WorksMessenger):
        return WorksLink(messenger, cfg, device=device or cfg.device, log=log)
    return None




# ---- 30초 한 바퀴 (설계 6.5) ----

ROUND_THREADS = 3
HOT = 600
MARGIN = 2
TOP_COUNT = 100
ROUND_PAGES = 2
GONE_BACKOFF = 3600.0  # 404·410 방을 다시 읽기까지: 1시간부터 두 배, 최대 하루
GONE_BACKOFF_MAX = 86400.0
ROUND_READ_BUDGET = 10.0  # 바퀴마다 드라이브(질문·보고 JSON) 읽기를 기다리는 시간


class WorksPoller:
    """한 바퀴: (방을 모르는 open 질문이 있으면) 채널 최상위 1회 + 스레드 방 ROUND_THREADS회.
    드라이브 읽기는 작업 스레드에서 ROUND_READ_BUDGET초만 기다린다: 드라이브가 멈춰도 봇의 tick은 멈추지 않는다.
    404·410인 방은 GONE_BACKOFF초(이어지면 두 배, 최대 GONE_BACKOFF_MAX초) 동안 읽지 않는다.
    방 커서 (초, messageId)는 기기 로컬이다. "지금 − MARGIN초"까지 다 지난 초만 확정한다.
    호출은 모두 기다리지 않는다(wait=False): 한도·일시 오류면 그 방 커서를 옮기지 않고 바퀴를 끝낸다."""

    def __init__(self, link: WorksLink, cfg: Config, *, wallclock: Optional[Callable[[], float]] = None,
                 sb_home: Optional[Path] = None, days: Optional[int] = None,
                 read_budget: float = ROUND_READ_BUDGET):
        import threading
        self.link = link
        self.cfg = cfg
        self.wallclock = wallclock or link.wallclock
        self.sb_home = Path(sb_home) if sb_home is not None else link.sb_home
        self.days = days
        self.read_budget = read_budget
        self._reading = threading.Lock()
        self._looked: dict = {}  # 원글 키 → 최상위에서 마지막으로 찾아본 시각 (방 찾기 차례)

    def _discover(self, state: dict, refs: List[str]) -> None:
        """방을 모르는 원글들의 threadChannelId를 채널 최상위 1쪽에서 찾는다. 쪽의 시작은 가장 오래 안 본 원글이다
        (가장 옛 원글에 고정하면, 답 없는 옛 질문 뒤로 TOP_COUNT개 넘게 지난 원글을 못 찾는다)."""
        secs = {r: p[0] for r, p in ((r, parse_key(r)) for r in refs) if p is not None}
        if not secs:
            return
        start = min(secs, key=lambda r: (self._looked.get(r, 0.0), secs[r]))
        channel = self.link.messenger.channel()
        msgs, _ = self.link.messenger.api.list(channel, base_sec=secs[start], count=TOP_COUNT, wait=False)
        now = self.wallclock()
        self._looked[start] = now
        for w in (read_msg(m, channel) for m in msgs):
            if w is not None and w.key in secs:
                self._looked[w.key] = now
                if w.thread_room:
                    state["rooms"][w.key] = w.thread_room

    def _drive_refs(self, today: str) -> Tuple[List[Tuple[str, Optional[str]]], List[Tuple[str, Optional[str]]]]:
        """드라이브(질문·보고 JSON)에서 (질문 원글, 방)과 (보고 원글, 방). 작업 스레드에서 돈다."""
        from sb.bot import CATCH_UP_DAYS, recent_report_refs
        from sb.messenger import open_questions, question_ref
        questions: List[Tuple[str, Optional[str]]] = []
        for q in open_questions(self.cfg, on_error=self.link.log):
            ref, room = question_ref(self.cfg, q.qid)
            if ref:
                questions.append((ref, room))
        reports: List[Tuple[str, Optional[str]]] = []
        for _, ref in recent_report_refs(self.cfg, today, self.days or CATCH_UP_DAYS):
            if parse_key(ref) is not None:
                reports.append((ref, self.link.messenger.thread_room(ref) or thread_room_of(self.cfg, ref)))
        return questions, reports

    def reading(self) -> bool:
        """앞 바퀴의 드라이브 읽기가 아직 돌고 있는가."""
        return self._reading.locked()

    def _read_drive(self, today: str):
        """_drive_refs를 read_budget초 안에서만 기다린다. 못 끝나면 None(이번 바퀴는 건너뜀).
        멈춘 읽기가 남아 있으면 새로 시작하지 않는다(멈춘 드라이브에 스레드가 쌓이지 않게)."""
        from sb.session_start import call_within
        if not self._reading.acquire(blocking=False):
            self.link.log("폴링: 앞 드라이브 읽기가 아직 끝나지 않아 이번 바퀴를 건너뜀")
            return None

        def work():
            try:
                return self._drive_refs(today)
            finally:
                self._reading.release()
        finished, value = call_within(work, self.read_budget, name="sb-works-refs")
        if not finished:
            self.link.log(f"폴링: 드라이브를 {self.read_budget:g}초 안에 읽지 못해 이번 바퀴를 건너뜀"
                          " (클라우드 드라이브가 멈췄을 수 있음)")
            return None
        return value

    def _candidates(self, state: dict, today: str) -> List[Tuple[str, str, str]]:
        got = self._read_drive(today)
        if got is None:
            return []
        questions = [(ref, room or state["rooms"].get(ref)) for ref, room in got[0]]
        reports = [(ref, room or state["rooms"].get(ref)) for ref, room in got[1]]
        unknown = [ref for ref, room in questions if not room]
        unknown += [ref for ref, room in reports if not room]  # 본문 보내기가 실패한 보고: 답하면 방이 생긴다
        if unknown:
            self._discover(state, unknown)
        out: List[Tuple[str, str, str]] = []
        for ref, room in reports:
            room = room or state["rooms"].get(ref)
            if room:
                out.append(("reply", ref, room))
        for ref, room in questions:
            room = room or state["rooms"].get(ref)
            if room:
                out.append(("answer", ref, room))
        return out

    def _order(self, cands: List[Tuple[str, str, str]], state: dict, now: float) -> List[Tuple[str, str, str]]:
        def key(c):
            cur = state["cursors"].get(c[2]) or {}
            hot = now - float(cur.get("hot_at") or 0) < HOT
            return (bool(cur.get("full")), not hot, float(cur.get("read_at") or 0))
        seen = set()
        uniq = []
        for c in cands:
            if c[2] not in seen:
                seen.add(c[2])
                uniq.append(c)
        return sorted(uniq, key=key)

    def _read(self, kind: str, ref: str, room: str, cur: dict, now: float) -> Tuple[List[Tuple[str, Reply]], dict]:
        parent = parse_key(ref)
        last = (int(cur.get("sec", parent[0] if parent else 0)), int(cur.get("id", 0)))
        msgs: List[WMsg] = []
        cursor: Optional[str] = None
        reached_end = False
        api = self.link.messenger.api
        for _ in range(ROUND_PAGES):
            page, cursor = (api.list(room, cursor=cursor, wait=False) if cursor
                            else api.list(room, base_sec=last[0], wait=False))
            msgs += [w for w in (read_msg(m, room) for m in page) if w is not None]
            if not cursor:
                reached_end = True
                break
        done = self.link.done_ids(msgs)
        limit = now - MARGIN
        hot_at = float(cur.get("hot_at") or 0)
        jobs: List[Tuple[str, Reply]] = []
        for w in sorted(msgs, key=lambda m: (m.sec, m.id)):
            if (w.sec, w.id) <= last:
                continue
            if w.sec > limit:
                break
            last = (w.sec, w.id)
            user = self.link.is_user_msg(w)
            if user or self.link._ours(w):
                hot_at = max(hot_at, float(w.sec))
            if user and w.id not in done:
                jobs.append((kind, Reply(room, ref, w.key, self.link.messenger.user, w.content)))
        new = {"sec": last[0], "id": last[1], "full": bool(cur.get("full")) or reached_end, "read_at": now,
               "hot_at": hot_at}
        return jobs, new

    def round(self, today: str) -> List[Tuple[str, Reply]]:
        now = self.wallclock()
        state = load_state(self.cfg, self.sb_home)
        jobs: List[Tuple[str, Reply]] = []
        try:
            ordered = [c for c in self._order(self._candidates(state, today), state, now)
                       if now >= float((state["cursors"].get(c[2]) or {}).get("skip_until") or 0)]
            for kind, ref, room in ordered[:ROUND_THREADS]:
                cur = state["cursors"].get(room) or {}
                try:
                    got, cur = self._read(kind, ref, room, cur, now)
                except MessengerError as e:
                    self.link.log(f"폴링: 방을 읽지 못함 ({kind}): {e}")
                    if getattr(e, "transient", False):
                        break
                    if getattr(e, "kind", None) in ("gone", "scope"):  # 사라진 방·접근 못 하는 방: 물러나 다른 방의 칸을 차지하지 않는다
                        gone = int(cur.get("gone") or 0) + 1
                        state["cursors"][room] = {**cur, "gone": gone, "read_at": now,
                                                  "skip_until": now + min(GONE_BACKOFF * 2 ** (gone - 1),
                                                                          GONE_BACKOFF_MAX)}
                    continue
                state["cursors"][room] = cur
                jobs += got
        except MessengerError as e:
            self.link.log(f"폴링: 채널을 읽지 못함: {e}")
        finally:
            fresh = load_state(self.cfg, self.sb_home)  # 같은 프로세스의 다른 쓰기(remember_room)를 잃지 않게 합친다
            fresh["rooms"].update(state["rooms"])
            fresh["cursors"].update(state["cursors"])
            save_state(self.cfg, self.sb_home, fresh)
        return jobs
