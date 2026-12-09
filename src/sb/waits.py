"""'아직 아님, 다음에 다시 본다' 상태의 기한 (리뷰 4-A).

다음 깨우기에 다시 보는 상태(드라이브 업로드 대기, 저장소 응답 없음, 내려받기 실패 등)는 모두 이 모듈로 잰다.
상태마다(key) 이어진 시간을 로컬(`~/.second-brain/state/<purpose>/waits/<key>.json`)에 적고, 기한을 넘겼는지 본다.

- 잠자기·쉬는 시간은 기다린 시간에 넣지 않는다. 관찰 사이의 틈이 GAP보다 길면 GAP만 더한다.
  그래서 밤새 잠잔 뒤 첫 관찰에서 기한을 넘겼다고 보지 않는다(리뷰 3-5와 같은 뜻).
- ident가 바뀌면(예: 기다리던 probe가 다른 probe로 바뀜) 새 기다림으로 0부터 잰다.
- 부르는 쪽은 기한을 넘기면 (1) 그 상태를 끝내거나(drive: probe를 버림) (2) 사용자에게 알린다(routine).
- observe·clear·all_waits는 로컬 파일을 다루므로 OSError를 낼 수 있다. 부르는 쪽은 모두 그것을 잡아 남기고
  (로그·reason·doctor 줄), 자기 판정·결과는 그대로 낸다 (리뷰 5-4). peek은 읽지 못하면 None이다.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, List, Optional

from sb.config import Config
from sb.fsio import atomic_write_text

DEADLINE = 3 * 3600
GAP = 30 * 60


@dataclass(frozen=True)
class Wait:
    key: str
    ident: str
    waited: float  # 초. 잠자기 틈을 뺀 관찰 시간
    first: str     # 처음 본 시각(ISO)
    last: str      # 마지막으로 본 시각(ISO)
    reason: str    # 마지막 이유

    @property
    def overdue(self) -> bool:
        return self.waited >= DEADLINE


def _dir(cfg: Config, sb_home: Path) -> Path:
    return Path(sb_home) / "state" / cfg.purpose / "waits"


def peek(cfg: Config, key: str, *, sb_home: Path) -> Optional[Wait]:
    try:
        data = json.loads((_dir(cfg, sb_home) / f"{key}.json").read_text(encoding="utf-8"))
        return Wait(str(data["key"]), str(data["ident"]), float(data["waited"]), str(data["first"]),
                    str(data["last"]), str(data["reason"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def observe(cfg: Config, key: str, now: datetime, reason: str, *, sb_home: Path, ident: str = "") -> Wait:
    """이 상태를 지금 한 번 더 봤다고 적고, 이어진 시간을 돌려준다."""
    prev = peek(cfg, key, sb_home=sb_home)
    waited, first = 0.0, now.isoformat()
    if prev is not None and prev.ident == ident:
        first = prev.first
        try:
            gap = (now - datetime.fromisoformat(prev.last)).total_seconds()
        except (ValueError, TypeError):
            gap = 0.0
        waited = prev.waited + min(max(gap, 0.0), GAP)
    w = Wait(key, ident, waited, first, now.isoformat(), reason)
    atomic_write_text(_dir(cfg, sb_home) / f"{key}.json", json.dumps(asdict(w), ensure_ascii=False) + "\n")
    return w


def clear(cfg: Config, keys: Iterable[str], *, sb_home: Path) -> None:
    for key in keys:
        try:
            (_dir(cfg, sb_home) / f"{key}.json").unlink()
        except FileNotFoundError:
            pass


def all_waits(cfg: Config, *, sb_home: Path) -> List[Wait]:
    folder = _dir(cfg, sb_home)
    if not folder.is_dir():
        return []
    out = [peek(cfg, p.stem, sb_home=sb_home) for p in sorted(folder.glob("*.json"))]
    return [w for w in out if w is not None]
