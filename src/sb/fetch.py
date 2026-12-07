"""D85: brain의 dataless 파일을 Claude가 열기 전에 내려받는다.

Claude Code 프로세스 자신(Read 도구)과 Bash 도구의 rg는 내려받기 정책이 꺼져 있어 dataless 파일을 열지 못한다.
sb는 시작할 때 정책을 켜므로(fsio.allow_dataless_download), PreToolUse(Read) hook과 `sb roots`가 대신 열어
내려받아 둔다. 한 번 내려받은 파일은 정책과 상관없이 열린다.

멈춘 마운트나 느린 내려받기에 막히지 않게 데몬 스레드에서 budget초만 기다린다. 남은 스레드는
session_start._workers에 올려, hook·sb roots가 출력 뒤 os._exit로 바로 끝나게 한다.
"""
from __future__ import annotations

import errno
import os
import sys
import threading
from pathlib import Path
from typing import Callable, Iterable, Optional, Tuple

from sb import session_start as _ss

FETCH_BUDGET = 8.0  # hook timeout(10초)보다 짧게

LOCAL, FETCHED, MISSING, BLOCKED, ERROR, TIMEOUT, OUTSIDE = (
    "local", "fetched", "missing", "blocked", "error", "timeout", "outside")


def _materialize(path: Path) -> None:
    """한 바이트를 읽으면 File Provider가 파일 전체를 내려받은 뒤에 돌려준다."""
    with open(path, "rb") as f:
        f.read(1)


def _run(work: Callable[[], None], budget: float) -> bool:
    """budget초 안에 끝났으면 True."""
    worker = threading.Thread(target=work, name="sb-fetch", daemon=True)
    _ss._workers.append(worker)
    worker.start()
    worker.join(budget)
    return not worker.is_alive()


def _fetch_one(path: Path) -> str:
    try:
        if not _ss.is_dataless(path):
            return LOCAL
        _materialize(path)
        return FETCHED
    except FileNotFoundError:
        return MISSING
    except OSError as e:
        return BLOCKED if e.errno == errno.EDEADLK else ERROR


def fetch_file(path: Path, budget: float = FETCH_BUDGET, root: Optional[Path] = None) -> str:
    """root를 주면 path가 그 아래일 때만 내려받는다(아니면 OUTSIDE). realpath도 멈춘 마운트에서 막힐 수 있어 스레드에서 비교한다."""
    result = {}

    def work() -> None:
        try:
            if root is not None and not is_under(path, root):
                result["status"] = OUTSIDE
                return
            result["status"] = _fetch_one(Path(path))
        except Exception:  # 예: 경로의 NUL → realpath·stat의 ValueError. 스레드가 결과 없이 죽지 않게 한다
            result["status"] = ERROR

    if not _run(work, budget):
        return TIMEOUT
    return result.get("status", ERROR)


def fetch_tree(roots: Iterable[Path], budget: float = FETCH_BUDGET, suffix: str = ".md") -> Tuple[int, int, bool]:
    """roots 아래 suffix 파일 중 dataless인 것을 내려받는다. (내려받은 수, 실패한 수, 시간 안에 끝났는지)."""
    counts = {"fetched": 0, "failed": 0}
    roots = [Path(r) for r in roots]

    def work() -> None:
        for root in roots:
            for dirpath, _, files in os.walk(str(root)):
                for name in files:
                    if not name.endswith(suffix):
                        continue
                    status = _fetch_one(Path(dirpath) / name)
                    if status == FETCHED:
                        counts["fetched"] += 1
                    elif status in (BLOCKED, ERROR):
                        counts["failed"] += 1

    finished = _run(work, budget)
    return counts["fetched"], counts["failed"], finished


def is_under(path: Path, root: Path) -> bool:
    """심볼릭 링크를 푼 경로(realpath)로 비교한다. record_read의 resolve()와 맞추고, brain_root를 링크로 적어도
    실제 경로로 Read하면(또는 그 반대) 내려받기를 건너뛰지 않게 한다. macOS 볼륨은 보통 대소문자를 가리지 않으므로
    darwin에서는 casefold로 비교한다. realpath는 경로 조각을 lstat만 하므로 dataless 파일을 내려받지 않지만,
    멈춘 마운트에서는 막힐 수 있어 스레드 안에서 부른다(fetch_file의 root)."""
    p, r = os.path.realpath(str(path)), os.path.realpath(str(root))
    if sys.platform == "darwin":
        p, r = p.casefold(), r.casefold()
    try:
        Path(p).relative_to(Path(r))
        return True
    except ValueError:
        return False
