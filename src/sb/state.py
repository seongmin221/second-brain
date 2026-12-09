"""brain 저장소의 state(루틴·봇만 씀, D70)와 기기 로컬 표시(~/.second-brain/state/<purpose>/)."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

from sb import __version__
from sb.config import SB_HOME, Config
from sb.fsio import atomic_write_text


class StateError(Exception):
    pass


def parse_version(s: str) -> Tuple[int, ...]:
    """"0.10.1" → (0, 10, 1). 숫자가 아닌 조각이 있으면 ValueError."""
    parts = str(s).split(".")
    if not all(p.isdigit() for p in parts):
        raise ValueError(f"버전 형식이 아님: {s!r}")
    return tuple(int(p) for p in parts)


def state_dir(cfg: Config) -> Path:
    return cfg.brain_root / "state"


def read_json(path: Path) -> Optional[dict]:
    """없으면 None. 깨진 JSON이거나 객체가 아니면 StateError."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        data = json.loads(text)
    except ValueError as e:
        raise StateError(f"JSON이 깨짐: {path} ({e})") from e
    if not isinstance(data, dict):
        raise StateError(f"JSON 객체가 아님: {path}")
    return data


def write_json(path: Path, obj: dict) -> None:
    atomic_write_text(Path(path), json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


@dataclass(frozen=True)
class LastRun:
    date: str
    device: str
    sb_version: str
    run_id: str
    started_at: str
    finished_at: str
    status: str  # "ok" | "failed"
    failed_step: Optional[str]


_LAST_RUN_FIELDS = tuple(LastRun.__dataclass_fields__)


def _last_run_path(cfg: Config) -> Path:
    return state_dir(cfg) / "last-run.json"


def read_last_run(cfg: Config) -> Optional[LastRun]:
    data = read_json(_last_run_path(cfg))
    if data is None:
        return None
    try:
        return LastRun(**{k: data.get(k) for k in _LAST_RUN_FIELDS})
    except TypeError as e:  # pragma: no cover - 모든 필드를 이름으로 넘기므로 생기지 않는다
        raise StateError(f"last-run 형식이 틀림: {e}") from e


def write_last_run(cfg: Config, lr: LastRun) -> None:
    write_json(_last_run_path(cfg), {"v": 1, **asdict(lr)})


def ran_today(lr: Optional[LastRun], today: str) -> bool:
    return lr is not None and lr.date == today and lr.status == "ok"


def newer_than_me(lr: Optional[LastRun], mine: str = __version__) -> bool:
    """다른 기기가 더 새 sb로 돌았으면 True. 비교할 수 없는 값이면 False (로그는 부른 쪽)."""
    if lr is None:
        return False
    try:
        return parse_version(lr.sb_version) > parse_version(mine)
    except (ValueError, TypeError):
        return False


def local_dir(cfg: Config, sb_home: Path = SB_HOME) -> Path:
    return Path(sb_home) / "state" / cfg.purpose


def local_get(cfg: Config, name: str, sb_home: Path = SB_HOME) -> Optional[str]:
    """파일 첫 줄. 없거나 읽지 못하면 None."""
    try:
        text = (local_dir(cfg, sb_home) / name).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    lines = text.splitlines()
    return lines[0] if lines else ""


def local_set(cfg: Config, name: str, value: str, sb_home: Path = SB_HOME) -> None:
    atomic_write_text(local_dir(cfg, sb_home) / name, value + "\n")


def local_clear(cfg: Config, name: str, sb_home: Path = SB_HOME) -> None:
    try:
        (local_dir(cfg, sb_home) / name).unlink()
    except FileNotFoundError:
        pass


def once_per_day(cfg: Config, key: str, today: str, sb_home: Path = SB_HOME) -> bool:
    """notified-<key>가 오늘이 아니면 오늘로 쓰고 True. 하루 한 번만 알릴 것에 쓴다."""
    name = f"notified-{key}"
    if local_get(cfg, name, sb_home) == today:
        return False
    local_set(cfg, name, today, sb_home)
    return True


def new_run_id(cfg: Config, now: datetime) -> str:
    return f"{now:%Y%m%dT%H%M%S}-{cfg.device}"
