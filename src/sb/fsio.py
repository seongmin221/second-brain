"""모든 파일 쓰기의 통로. 2단계 이후 LLM 판단(JSON)을 반영하는 스크립트도 이 함수를 쓴다 (D79, D80)."""
from __future__ import annotations

import ctypes
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

# <sys/resource.h>: 이 프로세스가 dataless 파일(아직 내려받지 않은 iCloud·WORKS 파일)을 열 때 내려받게 한다.
IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES = 3
IOPOL_SCOPE_PROCESS = 0
IOPOL_MATERIALIZE_DATALESS_FILES_ON = 2


def allow_dataless_download(libc=None) -> bool:
    """D85: Claude Code가 띄운 프로세스는 이 정책이 꺼진 채 시작해, dataless 파일을 열면 EDEADLK가 난다.
    이 프로세스(와 자식)만 켠다. 켰으면 True. macOS가 아니거나 실패하면 False이고 아무 일도 하지 않는다."""
    if sys.platform != "darwin":
        return False
    try:
        lib = libc if libc is not None else ctypes.CDLL(None)
        return lib.setiopolicy_np(IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, IOPOL_SCOPE_PROCESS,
                                  IOPOL_MATERIALIZE_DATALESS_FILES_ON) == 0
    except (OSError, AttributeError):
        return False


def append_jsonl(path: Path, obj: dict) -> None:
    """JSON 한 줄을 O_APPEND로 한 번에 쓴다. 여러 프로세스가 같은 파일에 써도 줄이 섞이지 않게."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        view = memoryview(data)
        while view:  # 보통 한 번에 끝난다. 덜 쓰였으면 나머지를 마저 써서 줄이 잘린 채 남지 않게 한다.
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)


def atomic_write_text(path: Path, text: str) -> None:
    """같은 폴더 임시 파일 → os.replace. 심볼릭 링크면 링크를 지우지 않고 가리키는 파일을 바꾸고, 기존 권한을 지킨다."""
    path = Path(path)
    if path.is_symlink():  # 예: dotfiles 저장소로 이어 둔 ~/.claude/settings.json
        path = Path(os.path.realpath(str(path)))
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if path.exists():
            os.chmod(tmp, stat.S_IMODE(os.stat(str(path)).st_mode))
        os.replace(tmp, str(path))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def move(src: Path, dst: Path) -> None:
    """src를 dst로 옮긴다. dst가 이미 있으면 FileExistsError이고 아무것도 바꾸지 않는다. 상위 폴더는 만든다."""
    src, dst = Path(src), Path(dst)
    if dst.exists() or dst.is_symlink():
        raise FileExistsError(f"옮길 곳에 이미 파일이 있음: {dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.rename(str(src), str(dst))
