"""드라이브 접근 판정 (D86, 결정 A).

루틴과 봇은 brain 저장소가 "지금 업로드되는지"를 본 뒤에만 저장소를 바꾼다. 업로드는 정상이어도
15분–1시간 걸리므로 방금 쓴 파일을 기다리지 않는다. Stop hook 깨우기(와 봇)가 기기별 probe 두 칸을
번갈아 쓰고, 판정은 방금 쓴 칸이 아닌 앞 칸이 그사이 올라갔는지만 본다(대기 0초).

판정할 앞 칸이 판정되기 전(올라간 것을 보거나 쓸모없다고 볼 때까지)에는 새 probe로 덮어쓰지 않는다
(리뷰 2-1). 5분마다 번갈아 덮어쓰면 판정할 칸이 늘 5분 전 것이라 업로드(15분–1시간)를 따라잡지 못한다.
- 업로드를 3시간(STUCK_AFTER) 넘게 못 보면 stuck: 기준은 이 기기가 그 probe를 "안 올라감"으로 처음 본 시각
  (로컬 `probe-first-miss` = "<probe ts> <처음 본 시각>")이다. 잠자기 뒤 거짓 알림을 막는다 (리뷰 3-5).
- 올라갔어도 3시간 넘게 전에 쓴 probe는 "지금" 업로드된다는 증거가 아니므로 통과시키지 않고 새 probe를 쓰게 한다.
- 로컬 `probe-judged`에 판정을 마친 probe의 ts를 둔다. write_probe는 앞 칸의 ts가 이것과 같을 때만 새로 쓴다.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from sb.config import SB_HOME, Config
from sb.session_start import call_within
from sb.state import StateError, local_get, local_set, read_json, state_dir, write_json

SLOTS = ("a", "b")
STUCK_AFTER = 3 * 3600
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


@dataclass(frozen=True)
class Access:
    ok: bool
    reason: str  # 로그용 한 줄
    stuck: bool = False
    not_cloud: bool = False  # isUploaded가 None: 업로드가 늦은 것이 아니라 값을 읽을 수 없다


def _older_than(now: datetime, ts: str, seconds: float) -> bool:
    try:
        return (now - datetime.fromisoformat(ts)).total_seconds() > seconds
    except (ValueError, TypeError):
        return False


def _first_miss(cfg: Config, ts: str, now: datetime, sb_home: Path, record: bool) -> datetime:
    """이 probe(ts)를 "안 올라감"으로 처음 본 시각. record면 처음일 때 지금으로 적는다."""
    mark = (local_get(cfg, "probe-first-miss", sb_home) or "").split(" ")
    if len(mark) == 2 and mark[0] == ts:
        try:
            return datetime.fromisoformat(mark[1])
        except ValueError:
            pass
    if record:
        local_set(cfg, "probe-first-miss", f"{ts} {now.isoformat()}", sb_home)
    return now


def check_access(cfg: Config, now: datetime, sb_home: Path = SB_HOME,
                 uploaded: Callable[[Path], Optional[bool]] = is_uploaded, record: bool = True) -> Access:
    """방금 쓴 칸이 아닌 앞 칸의 probe가 업로드됐는지 본다. 기다리지 않는다.
    record=False(doctor)면 로컬 판정 상태(probe-judged, probe-first-miss)를 바꾸지 않는다 (리뷰 3-9)."""
    current = local_get(cfg, "probe-slot", sb_home)
    if current not in SLOTS:
        return Access(False, "앞 probe 없음")
    other = _other_slot(current)
    ts = local_get(cfg, f"probe-ts-{other}", sb_home)
    if not ts:
        return Access(False, "앞 probe 없음")
    path = probe_path(cfg, other)

    def judged() -> None:
        if record:
            local_set(cfg, "probe-judged", ts, sb_home)

    def not_ok(reason: str, not_cloud: bool = False) -> Access:
        stuck = (now - _first_miss(cfg, ts, now, sb_home, record)).total_seconds() > STUCK_AFTER
        return Access(False, reason, stuck, not_cloud)

    def unusable(reason: str) -> Access:  # 기다려도 올라가지 않을 probe: 판정을 마쳐 새 probe를 쓰게 한다
        judged()
        return Access(False, reason)

    try:
        finished, data = call_within(lambda: read_json(path), READ_BUDGET, name="sb-probe-read")
    except (StateError, OSError) as e:
        return not_ok(f"앞 probe를 읽지 못함 ({type(e).__name__}: {e})")
    if not finished:
        return not_ok(f"앞 probe를 {READ_BUDGET:g}초 안에 읽지 못함 (클라우드 드라이브가 멈췄을 수 있음)")
    if data is None:
        return unusable(f"앞 probe 파일이 없음 ({other}), 새 probe를 씀")
    if data.get("ts") != ts:
        return unusable(f"앞 probe의 ts가 기록과 다름 ({other}: {data.get('ts')} ≠ {ts}), 새 probe를 씀")
    result = uploaded(path)
    if result is True:
        judged()
        if _older_than(now, ts, STUCK_AFTER):  # 오래된 probe는 "지금" 올라간다는 증거가 아니다 (ts 기준)
            return Access(False, f"앞 probe가 오래됨({ts} 쓴 probe, 새 probe를 씀)")
        return Access(True, f"업로드됨({ts} 쓴 probe)")
    if result is False:
        return not_ok(f"업로드되지 않음({ts} 쓴 probe)")
    # 결정 A는 유지한다(ok로 보지 않는다). 알림·doctor가 원인을 맞게 말하도록 표시만 한다 (리뷰 1-5)
    return not_ok(NOT_CLOUD, not_cloud=True)
