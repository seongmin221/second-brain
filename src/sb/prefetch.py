"""D83 §3 (결정 B): 내려받지 않았거나 읽다 시간을 넘긴 iCloud 원본을, 떼어 낸 프로세스가 한 번 읽어
iCloud가 내려받게 한다. 다음 세션이 최신본을 읽게 하려는 것이다.

- 이 기기(macOS 26.2)의 brctl에는 download 명령이 없어 쓰지 않는다 (docs/notes/icloud-download.md).
- iCloud 경로(~/Library/Mobile Documents/ 아래)만. WORKS 등 다른 경로는 건너뛴다.
- 떼어 낸 프로세스는 스스로 MAX_SECONDS(10분) 상한을 두고 넘으면 끝낸다 (macOS에는 timeout 명령이 없다).
- 같은 파일에 이미 돌고 있으면(잠금 파일의 pid가 살아 있음) 또 띄우지 않는다.

이 파일은 자식 프로세스로 직접 실행된다(`python prefetch.py <경로> <잠금 파일> <초>`). 그래서 sb 패키지를 import하지 않는다."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, List

MAX_SECONDS = 600
ICLOUD_ROOT = Path.home() / "Library" / "Mobile Documents"
_CHUNK = 1 << 20


def _under(path: Path, root: Path) -> bool:
    try:
        Path(os.path.abspath(str(path))).relative_to(Path(os.path.abspath(str(root))))
        return True
    except ValueError:
        return False


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _lock_alive(lock: Path) -> bool:
    try:
        age = time.time() - lock.stat().st_mtime
        text = lock.read_text().strip()
    except OSError:
        return False
    if age > MAX_SECONDS + 60:  # 자식이 상한을 넘겨도 남아 있을 수 없다
        return False
    if not text:  # 부모가 pid를 아직 적지 않음
        return True
    try:
        return _pid_alive(int(text))
    except ValueError:
        return False


def _take_lock(lock: Path) -> bool:
    for _ in range(2):
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.close(fd)
            return True
        except FileExistsError:
            if _lock_alive(lock):
                return False
            try:
                lock.unlink()
            except FileNotFoundError:
                pass
    return False


def request_download(path: Path, sb_home: Path, popen: Callable = subprocess.Popen) -> bool:
    """떼어 낸 읽기 프로세스를 띄웠으면 True. 기다리지 않는다."""
    if not _under(path, ICLOUD_ROOT):
        return False
    lock_dir = Path(sb_home) / "cache" / "prefetch"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = lock_dir / (hashlib.sha1(str(path).encode("utf-8")).hexdigest() + ".lock")
    if not _take_lock(lock):
        return False
    try:
        proc = popen([sys.executable, str(Path(__file__).resolve()), str(path), str(lock), str(MAX_SECONDS)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)
    except Exception:
        try:
            lock.unlink()
        except OSError:
            pass
        return False
    try:
        lock.write_text(str(proc.pid))
    except OSError:
        pass
    return True


def main(argv: List[str]) -> int:
    """자식 프로세스: 파일을 끝까지 한 번 읽고(내려받기 유발) 잠금을 지운다. 상한을 넘기면 그냥 끝낸다."""
    target, lock, limit = Path(argv[0]), Path(argv[1]), float(argv[2])
    try:
        lock.write_text(str(os.getpid()))
    except OSError:
        pass

    def read() -> None:
        try:
            with open(str(target), "rb") as f:
                while f.read(_CHUNK):
                    pass
        except Exception:
            pass

    worker = threading.Thread(target=read, daemon=True)
    worker.start()
    worker.join(limit)
    try:
        lock.unlink()
    except OSError:
        pass
    os._exit(0)  # 막힌 읽기 스레드를 기다리지 않는다


if __name__ == "__main__":
    main(sys.argv[1:])
