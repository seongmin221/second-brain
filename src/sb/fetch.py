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
import threading
from pathlib import Path
from typing import Callable, Iterable, Tuple

from sb import session_start as _ss

FETCH_BUDGET = 8.0  # hook timeout(10초)보다 짧게

LOCAL, FETCHED, MISSING, BLOCKED, ERROR, TIMEOUT = "local", "fetched", "missing", "blocked", "error", "timeout"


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


def fetch_file(path: Path, budget: float = FETCH_BUDGET) -> str:
    result = {}

    def work() -> None:
        result["status"] = _fetch_one(Path(path))

    if not _run(work, budget):
        return TIMEOUT
    return result["status"]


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
    """경로만 비교한다(실제 파일을 건드리지 않는다)."""
    try:
        Path(os.path.abspath(str(path))).relative_to(Path(os.path.abspath(str(root))))
        return True
    except ValueError:
        return False
