"""모든 파일 쓰기의 통로. 2단계 이후 LLM 판단(JSON)을 반영하는 스크립트도 이 함수를 쓴다 (D79, D80)."""
from __future__ import annotations

import json
import os
import stat
import tempfile
from pathlib import Path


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
