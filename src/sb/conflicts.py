"""클라우드 충돌 사본 판정 (D14, D61, 리뷰 4-2).

충돌 사본은 고치지 않는 파일이다. 루틴(찾아 알리기)과 NoteStore(정본 고르기)가 이 판정 하나를 같이 쓴다.
- iCloud: `a 2.md`는 같은 폴더에 `a.md`가 있을 때만 사본이다(`Python 3.md` 같은 정상 이름을 거른다).
- WORKS 드라이브: `Conflict_`로 시작하는 이름.
"""
from __future__ import annotations

import re
from typing import Collection

_ICLOUD_COPY = re.compile(r"^(?P<stem>.+) \d+(?P<ext>\.[^.]+)?$")
_WORKS_COPY = re.compile(r"^Conflict_")


def is_conflict_copy(name: str, siblings: Collection[str]) -> bool:
    """name이 충돌 사본인가. siblings는 같은 폴더의 파일 이름들(name 포함이어도 됨)."""
    if _WORKS_COPY.match(name):
        return True
    m = _ICLOUD_COPY.match(name)
    return bool(m) and f"{m.group('stem')}{m.group('ext') or ''}" in siblings
