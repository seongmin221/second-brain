"""드라이브 접근 판정 (D86, 결정 A).

루틴과 봇은 brain 저장소가 "지금 업로드되는지"를 본 뒤에만 저장소를 바꾼다. 업로드는 정상이어도
15분–1시간 걸리므로 방금 쓴 파일을 기다리지 않는다. Stop hook 깨우기(와 봇)가 기기별 probe 두 칸을
번갈아 쓰고, 판정은 방금 쓴 칸이 아닌 앞 칸이 그사이 올라갔는지만 본다(대기 0초).

판정할 앞 칸이 판정되기 전에는 새 probe로 덮어쓰지 않는다(리뷰 2-1). 5분마다 번갈아 덮어쓰면 판정할 칸이 늘
5분 전 것이라 업로드(15분–1시간)를 따라잡지 못한다. 로컬 `probe-judged`에 판정을 마친 probe의 ts를 두고,
write_probe는 앞 칸의 ts가 이것과 같을 때만 새로 쓴다.

판정 결과는 셋 중 하나다(리뷰 4-A). 어느 것도 끝없이 이어지지 않는다.
- ok: 앞 probe가 올라갔고 FRESH_FOR(3시간) 안에 쓴 것. 판정을 끝낸다.
- unusable: 이 probe로는 판정할 수 없다(깨짐·없음·ts 다름·오래됨·기다림 기한 넘김). 판정을 끝내 새 probe를 쓰게 한다.
- pending: 정말로 업로드를 기다리는 중(안 올라감·업로드 상태를 못 읽음·일시적 읽기 실패). 기다린 시간을
  sb.waits로 재고(잠자기 틈 제외), 기한(waits.DEADLINE)을 넘기면 unusable로 바꾼다.
사용자 알림은 루틴이 "드라이브 업로드를 확인하지 못함" 기다림으로 따로 잰다(sb.routine).
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from sb import waits
from sb.config import SB_HOME, Config
from sb.session_start import call_within
from sb.state import StateError, local_get, local_set, read_json, state_dir, write_json

SLOTS = ("a", "b")
FRESH_FOR = 3 * 3600  # 올라갔어도 이보다 오래전에 쓴 probe는 "지금" 올라간다는 증거가 아니다
PROBE_WAIT = "probe"  # sb.waits key
READ_BUDGET = 5.0

# 경로를 argv로 받아 "true"·"false"·"none" 한 단어를 낸다. 클라우드 파일이 아니거나 값을 못 읽으면 "none".
# docs/notes/routine-probe.md 4절에서 fileproviderctl evaluate의 isUploaded와 같은 값을 냈다.
_JXA = """ObjC.import('Foundation');
function run(argv) {
  var url = $.NSURL.fileURLWithPath(argv[0]);
  var ubi = Ref(), up = Ref(), err = Ref();
  if (!url.getResourceValueForKeyError(ubi, $.NSURLIsUbiquitousItemKey, err) || !ubi[0] || !ubi[0].boolValue) return "none";
  if (!url.getResourceValueForKeyError(up, $.NSURLUbiquitousItemIsUploadedKey, err) || !up[0]) return "none";
  return up[0].boolValue ? "true" : "false";
}"""


def probe_path(cfg: Config, slot: str) -> Path:
    return state_dir(cfg) / "probe" / f"{cfg.device}-{slot}.json"


def _next_slot(current: Optional[str]) -> str:
    if current not in SLOTS:
        return SLOTS[0]
    return SLOTS[(SLOTS.index(current) + 1) % len(SLOTS)]


def _other_slot(current: str) -> str:
    return _next_slot(current)


def waiting_for(cfg: Config, sb_home: Path = SB_HOME) -> Optional[str]:
    """판정을 기다리는 앞 칸 probe의 ts. 없으면(앞 칸이 없거나 이미 판정함) None."""
    current = local_get(cfg, "probe-slot", sb_home)
    if current not in SLOTS:
        return None
    ts = local_get(cfg, f"probe-ts-{_other_slot(current)}", sb_home)
    if not ts or local_get(cfg, "probe-judged", sb_home) == ts:
        return None
    return ts


def write_probe(cfg: Config, now: datetime, sb_home: Path = SB_HOME) -> Optional[Path]:
    """다음 칸에 probe를 쓰고 그 경로를 돌려준다. 저장소가 없으면 아무것도 만들지 않고 None (D35).
    다음 칸은 판정할 앞 칸이므로, 그 칸이 아직 판정 전이면 덮어쓰지 않고 None (리뷰 2-1).
    저장소가 멈췄을 수 있으므로 부르는 쪽이 call_within 안에서 부른다."""
    if waiting_for(cfg, sb_home) is not None:
        return None
    if not cfg.brain_root.is_dir():
        return None
    slot = _next_slot(local_get(cfg, "probe-slot", sb_home))
    ts = now.isoformat()
    path = probe_path(cfg, slot)
    write_json(path, {"v": 1, "device": cfg.device, "slot": slot, "ts": ts})
    local_set(cfg, "probe-slot", slot, sb_home)
    local_set(cfg, f"probe-ts-{slot}", ts, sb_home)
    return path


def is_uploaded(path: Path, timeout: float = 10.0, run: Callable = subprocess.run) -> Optional[bool]:
    """NSURLUbiquitousItemIsUploadedKey. 클라우드 파일이 아니거나, 실패하거나, 시간이 지나면 None."""
    try:
        proc = run(["osascript", "-l", "JavaScript", "-e", _JXA, str(path)],
                   capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    word = (proc.stdout or "").strip()
    return {"true": True, "false": False}.get(word)


NOT_CLOUD = "클라우드 파일이 아님(업로드 상태를 읽을 수 없음)"
OK, PENDING, UNUSABLE = "ok", "pending", "unusable"


@dataclass(frozen=True)
class Access:
    state: str  # OK | PENDING | UNUSABLE
    reason: str  # 로그용 한 줄

    @property
    def ok(self) -> bool:
        return self.state == OK


def _older_than(now: datetime, ts: str, seconds: float) -> bool:
    try:
        return (now - datetime.fromisoformat(ts)).total_seconds() > seconds
    except (ValueError, TypeError):
        return False


def check_access(cfg: Config, now: datetime, sb_home: Path = SB_HOME,
                 uploaded: Callable[[Path], Optional[bool]] = is_uploaded, record: bool = True) -> Access:
    """방금 쓴 칸이 아닌 앞 칸의 probe가 업로드됐는지 본다. 기다리지 않는다.
    record=False(doctor)면 로컬 판정 상태(probe-judged, 기다림 기록)를 바꾸지 않는다 (리뷰 3-9)."""
    current = local_get(cfg, "probe-slot", sb_home)
    ts = local_get(cfg, f"probe-ts-{_other_slot(current)}", sb_home) if current in SLOTS else None
    if not ts:  # 판정할 probe가 없다. 다음 깨우기가 probe를 쓴다(write_probe를 막는 것이 없음)
        return Access(PENDING, "앞 probe 없음")
    other = _other_slot(current)  # type: ignore[arg-type]
    path = probe_path(cfg, other)

    # 로컬 기록(probe-judged, 기다림)을 쓰지 못해도 판정은 그대로 돌려주고, 실패는 reason에 남긴다 (리뷰 5-4).
    # 부르는 쪽(루틴은 로그에, doctor는 줄에)이 reason을 보여 준다. 판정 결과를 예외로 바꾸지 않는다.
    def finish(state: str, reason: str) -> Access:  # 이 probe의 판정을 끝낸다
        if record:  # 둘은 따로 한다: 하나가 실패해도 다른 하나는 한다 (리뷰 6-7)
            for what, write in (("probe-judged", lambda: local_set(cfg, "probe-judged", ts, sb_home)),
                                ("기다림 지우기", lambda: waits.clear(cfg, [PROBE_WAIT], sb_home=sb_home))):
                try:
                    write()
                except OSError as e:
                    reason += f" (로컬 기록 실패, {what}: {type(e).__name__}: {e})"
        return Access(state, reason)

    def pending(reason: str) -> Access:
        w: Optional[waits.Wait] = None
        if record:
            try:
                w = waits.observe(cfg, PROBE_WAIT, now, reason, sb_home=sb_home, ident=ts)
            except OSError as e:  # 기한을 잴 수 없다. 루틴의 access 기다림이 이어진 시간을 재고 알린다 (리뷰 6-6)
                return Access(PENDING, f"{reason} (로컬 기록 실패, 기다림: {type(e).__name__}: {e})")
        else:
            w = waits.peek(cfg, PROBE_WAIT, sb_home=sb_home)
            w = w if w is not None and w.ident == ts else None
        if w is not None and w.overdue:
            return finish(UNUSABLE, f"{reason}: {w.waited / 3600:.1f}시간 기다려도 그대로라 새 probe를 씀")
        return Access(PENDING, reason)

    try:
        finished, data = call_within(lambda: read_json(path), READ_BUDGET, name="sb-probe-read")
    except StateError as e:  # 깨진 probe는 기다려도 고쳐지지 않는다
        return finish(UNUSABLE, f"앞 probe가 깨짐 ({other}: {e}), 새 probe를 씀")
    except OSError as e:
        return pending(f"앞 probe를 읽지 못함 ({type(e).__name__}: {e})")
    if not finished:
        return pending(f"앞 probe를 {READ_BUDGET:g}초 안에 읽지 못함 (클라우드 드라이브가 멈췄을 수 있음)")
    if not isinstance(data, dict):
        return finish(UNUSABLE, f"앞 probe 파일이 없음 ({other}), 새 probe를 씀")
    if data.get("ts") != ts:
        return finish(UNUSABLE, f"앞 probe의 ts가 기록과 다름 ({other}: {data.get('ts')} ≠ {ts}), 새 probe를 씀")
    result = uploaded(path)
    if result is True:
        if _older_than(now, ts, FRESH_FOR):
            return finish(UNUSABLE, f"앞 probe가 오래됨({ts} 쓴 probe), 새 probe를 씀")
        return finish(OK, f"업로드됨({ts} 쓴 probe)")
    if result is False:
        return pending(f"업로드되지 않음({ts} 쓴 probe)")
    return pending(NOT_CLOUD)
