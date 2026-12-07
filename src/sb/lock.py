"""state/lock: 루틴과 봇이 brain 저장소를 한 번에 하나만 바꾸게 한다 (D70, D86).

클라우드 드라이브의 파일은 한 기기 안에서만 원자적이다. 다른 기기와의 동기화 지연으로 생기는 겹침은
설계대로 감수하고 충돌 사본 점검이 잡는다. 이 모듈은 같은 기기 안의 경합과 죽은 실행이 남긴 lock을 다룬다.
"""
from __future__ import annotations

import contextlib
import os
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterator, Optional

from sb.config import Config
from sb.state import StateError, read_json, state_dir, write_json

ROUTINE_TTL = 1800
BOT_TTL = 300
SETTLE = 0.5  # 쓴 뒤 다시 읽기 전 기다림. 같은 때 쓴 다른 프로세스의 쓰기가 끝나기를 기다린다


class LockBusy(Exception):
    def __init__(self, info: dict):
        super().__init__(f"lock을 다른 쪽이 잡고 있음: {info.get('holder')}@{info.get('device')}"
                         f" (만료 {info.get('expires_at')})")
        self.info = info


class LockLost(Exception):
    pass


def lock_path(cfg: Config) -> Path:
    return state_dir(cfg) / "lock"


def _read(path: Path) -> Optional[dict]:
    """깨진 파일은 {}로 본다 (만료된 것으로 다룬다)."""
    try:
        return read_json(path)
    except StateError:
        return {}


def _expires(info: dict) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(info.get("expires_at")))
    except ValueError:
        return None


def _live(info: Optional[dict], now: datetime) -> bool:
    if not info:
        return False
    exp = _expires(info)
    try:
        return exp is not None and exp > now
    except TypeError:  # 시간대 없는 값과 비교 → 해석할 수 없는 lock
        return False


class Lock:
    def __init__(self, cfg: Config, token: str, holder: str, ttl: int, data: dict,
                 took_over: Optional[dict] = None):
        self._cfg = cfg
        self._ttl = ttl
        self._data = data
        self.token = token
        self.holder = holder
        self.expires_at = datetime.fromisoformat(data["expires_at"])
        self.took_over = took_over

    def _mine(self) -> bool:
        info = _read(lock_path(self._cfg))
        return bool(info) and info.get("token") == self.token

    def refresh(self, now: datetime) -> None:
        if not self._mine():
            raise LockLost(f"lock을 잃음 ({self.holder}): {lock_path(self._cfg)}")
        expires_at = now + timedelta(seconds=self._ttl)
        self._data = {**self._data, "expires_at": expires_at.isoformat()}
        write_json(lock_path(self._cfg), self._data)
        self.expires_at = expires_at

    def release(self) -> None:
        if self._mine():
            try:
                lock_path(self._cfg).unlink()
            except FileNotFoundError:
                pass


def acquire(cfg: Config, holder: str, ttl: int, now: datetime, pid: Optional[int] = None,
            sleep: Callable[[float], None] = time.sleep) -> Lock:
    path = lock_path(cfg)
    current = _read(path)
    if _live(current, now):
        raise LockBusy(current)  # type: ignore[arg-type]
    took_over = current if current else None
    if current == {}:  # 깨진 파일
        took_over = {"broken": True}
    token = uuid.uuid4().hex
    data = {"v": 1, "token": token, "holder": holder, "device": cfg.device,
            "pid": os.getpid() if pid is None else pid,
            "acquired_at": now.isoformat(), "expires_at": (now + timedelta(seconds=ttl)).isoformat()}
    write_json(path, data)
    sleep(SETTLE)
    after = _read(path)
    if not after or after.get("token") != token:
        raise LockBusy(after or {"holder": None, "device": None})
    return Lock(cfg, token, holder, ttl, data, took_over)


@contextlib.contextmanager
def held(cfg: Config, holder: str, ttl: int, now: datetime, **kw) -> Iterator[Lock]:
    lock = acquire(cfg, holder, ttl, now, **kw)
    try:
        yield lock
    finally:
        lock.release()
