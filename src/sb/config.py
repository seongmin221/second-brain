"""기기 설정(~/.second-brain/config.json)과 brain 저장소 안 경로 (D37, D58, D61, D78)."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

SB_HOME = Path.home() / ".second-brain"
DEFAULT_CONFIG_PATH = SB_HOME / "config.json"
LOG_DIR = SB_HOME / "logs"

PURPOSES = ("personal", "work")
# $는 끝의 줄바꿈 앞에서도 맞으므로 \Z로 문자열 끝을 고정한다.
_DEVICE_RE = re.compile(r"^[a-z0-9-]+\Z")
_SESSION_RE = re.compile(r"^[A-Za-z0-9-]+\Z")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    purpose: str
    device: str
    brain_root: Path
    messenger: Optional[dict]


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> Config:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ConfigError(f"설정 파일이 없음: {path}") from e
    except (OSError, ValueError) as e:
        raise ConfigError(f"설정 파일을 읽지 못함: {path} ({e})") from e
    return config_from_dict(data)


def config_from_dict(data: object) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("설정은 JSON 객체여야 함")
    purpose = data.get("purpose")
    if purpose not in PURPOSES:
        raise ConfigError(f"purpose는 {PURPOSES} 중 하나여야 함: {purpose!r}")
    device = data.get("device")
    if not isinstance(device, str) or not _DEVICE_RE.match(device):
        raise ConfigError(f"device는 소문자·숫자·'-'만: {device!r}")
    root = data.get("brain_root")
    if not isinstance(root, str) or not root.strip():
        raise ConfigError("brain_root가 없음")
    brain_root = Path(root).expanduser()
    if not brain_root.is_absolute():  # 상대 경로는 hook마다 다른 작업 폴더 기준으로 풀려 엉뚱한 곳에 쓴다
        raise ConfigError(f"brain_root는 절대 경로여야 함: {root!r}")
    messenger = data.get("messenger")
    if messenger is not None:
        if not isinstance(messenger, dict) or not isinstance(messenger.get("type"), str):
            raise ConfigError("messenger는 null 또는 type이 있는 객체여야 함")
    return Config(purpose, device, brain_root, messenger)


def config_to_dict(cfg: Config) -> dict:
    return {"version": 1, "purpose": cfg.purpose, "device": cfg.device,
            "brain_root": str(cfg.brain_root), "messenger": cfg.messenger}


def valid_session_id(session_id: object) -> bool:
    return isinstance(session_id, str) and bool(_SESSION_RE.match(session_id))


def brain_available(cfg: Config) -> bool:
    return cfg.brain_root.is_dir()


def inbox_file(cfg: Config, session_id: str) -> Path:
    if not valid_session_id(session_id):
        raise ValueError(f"잘못된 session_id: {session_id!r}")
    return cfg.brain_root / "inbox" / f"{session_id}.jsonl"


def usage_file(cfg: Config) -> Path:
    return cfg.brain_root / "usage" / f"{cfg.purpose}-{cfg.device}.jsonl"


def search_roots(cfg: Config) -> List[Path]:
    return [p for p in (cfg.brain_root / n for n in ("base", "important", "projects")) if p.is_dir()]
