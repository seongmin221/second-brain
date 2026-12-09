"""state/lock: 루틴과 봇이 brain 저장소를 한 번에 하나만 바꾸게 한다 (D70, D86).

클라우드 드라이브의 파일은 한 기기 안에서도 "읽고-쓰고-다시 읽기"로는 원자적이지 않다. 그래서 같은 기기 안의
배타는 로컬 파일(~/.second-brain/state/<purpose>/lock.flock)의 fcntl.flock(LOCK_EX|LOCK_NB)으로 한다 (리뷰 3-6).
클라우드 `state/lock`은 기기 사이의 표시다. 다른 기기와의 동기화 지연으로 생기는 겹침은 설계대로 감수하고
충돌 사본 점검이 잡는다.

flock을 잡았는데 클라우드 lock이 이 기기 것이면, 그것을 잡은 프로세스는 이미 죽은 것이다(살아 있으면 flock을
쥐고 있다). 그래서 만료 전이어도 넘겨받는다.
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterator, Optional

from sb.config import SB_HOME, Config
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


class _LocalLock:
    """같은 기기 안의 배타. 프로세스가 죽으면 OS가 풀어 준다."""

    def __init__(self, fd: int):
        self._fd: Optional[int] = fd
        self._guard = threading.Lock()

    def close(self) -> None:
        """여러 번, 여러 스레드에서 불러도 fd는 꼭 한 번만 닫는다 (리뷰 5-3: 시간 초과로 남은 worker의
        release와 메인 스레드의 release_local이 겹칠 수 있다). 닫힌 번호를 다른 파일이 다시 받은 뒤 또 닫으면
        엉뚱한 파일을 닫으므로, fd를 자물쇠 안에서 꺼낸 쪽만 닫는다."""
        with self._guard:
            fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def local_lock(purpose: str, sb_home: Optional[Path] = None) -> _LocalLock:
    """같은 기기 안의 배타(용도별 하나). 루틴·봇은 저장소를 바꾸는 동안, 설치기는 job을 멈추는 동안 쥔다.
    못 잡으면 LockBusy. 쥔 쪽은 close()로 푼다."""
    sb_home = Path(sb_home) if sb_home is not None else SB_HOME
    path = Path(sb_home) / "state" / purpose / "lock.flock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise LockBusy({"holder": "같은 기기의 다른 프로세스", "device": "이 기기", "expires_at": "-"})
    return _LocalLock(fd)


class Lock:
    def __init__(self, cfg: Config, token: str, holder: str, ttl: int, data: dict,
                 took_over: Optional[dict] = None, local: Optional[_LocalLock] = None):
        self._local = local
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

    def release_local(self) -> None:
        """같은 기기 flock만 푼다. 저장소를 건드리지 않으므로 저장소가 멈춰도 막히지 않는다.
        저장소 lock을 풀지 못하고 끝날 때(멈춘 저장소)도 이 기기의 다음 실행·설치기를 막지 않게 한다 (리뷰 4-A)."""
        if self._local is not None:
            self._local.close()

    def release(self) -> None:
        try:
            if self._mine():
                try:
                    lock_path(self._cfg).unlink()
                except FileNotFoundError:
                    pass
        finally:
            if self._local is not None:
                self._local.close()


def acquire(cfg: Config, holder: str, ttl: int, now: datetime, pid: Optional[int] = None,
            sleep: Callable[[float], None] = time.sleep, sb_home: Optional[Path] = None) -> Lock:
    """같은 기기 flock을 먼저 잡고(못 잡으면 LockBusy), 그다음 클라우드 lock을 본다."""
    local = local_lock(cfg.purpose, sb_home)
    try:
        path = lock_path(cfg)
        current = _read(path)
        if _live(current, now) and current.get("device") != cfg.device:  # type: ignore[union-attr]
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
        return Lock(cfg, token, holder, ttl, data, took_over, local)
    except BaseException:
        local.close()
        raise


@contextlib.contextmanager
def held(cfg: Config, holder: str, ttl: int, now: datetime, *, pid: Optional[int] = None,
         sleep: Callable[[float], None] = time.sleep, sb_home: Optional[Path] = None) -> Iterator[Lock]:
    lock = acquire(cfg, holder, ttl, now, pid=pid, sleep=sleep, sb_home=sb_home)
    try:
        yield lock
    finally:
        lock.release()
