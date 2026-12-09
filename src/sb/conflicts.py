"""클라우드 충돌 사본 판정 (D14, D61, 리뷰 4-2, 5-1).

충돌 사본은 고치지 않는 파일이다. 루틴(찾아 알리기)과 NoteStore(정본 고르기)가 find_copies 하나를 같이 쓴다.

이름만으로는 사본을 가릴 수 없다(`Python.md` 옆의 정상 노트 `Python 3.md`). 그래서 id가 있는 파일(노트)은
내용으로 본다. 노트의 iCloud·WORKS 충돌 사본은 원본을 복사한 것이라 원본과 id가 같다.
- id가 있는 파일: 같은 id의 다른 파일이 있고, 이름도 사본 모양일 때만 사본이다. 같은 id의 파일이 모두 사본
  모양이면 아무것도 사본으로 보지 않는다(정본 후보가 사라지지 않게. 둘 이상이면 NoteStore가 중복으로 둔다).
- id가 없는 파일(frontmatter 없는 .md, 읽지 못한 노트, state/·inbox/의 파일): 이름 모양만으로 본다.

이름 모양(looks_like_copy):
- iCloud: `a 2.md`는 같은 폴더에 `a.md`가 있을 때만.
- WORKS 드라이브: `Conflict_`로 시작하는 이름.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Collection, Dict, List, Mapping, Optional, Sequence, Set

_ICLOUD_COPY = re.compile(r"^(?P<stem>.+) \d+(?P<ext>\.[^.]+)?$")
_WORKS_COPY = re.compile(r"^Conflict_")


def looks_like_copy(name: str, siblings: Collection[str]) -> bool:
    """이름이 충돌 사본 모양인가. siblings는 같은 폴더의 파일 이름들(name 포함이어도 됨)."""
    if _WORKS_COPY.match(name):
        return True
    m = _ICLOUD_COPY.match(name)
    return bool(m) and f"{m.group('stem')}{m.group('ext') or ''}" in siblings


def find_copies(files: Sequence[Path], ids: Mapping[Path, Optional[str]]) -> Set[Path]:
    """files 가운데 충돌 사본. ids는 파일 → id(없으면 None 또는 빠짐). siblings는 files에서 폴더별로 만든다."""
    siblings: Dict[Path, Set[str]] = {}
    for p in files:
        siblings.setdefault(p.parent, set()).add(p.name)
    copies: Set[Path] = set()
    by_id: Dict[str, List[Path]] = {}
    for p in files:
        note_id = ids.get(p)
        if note_id:
            by_id.setdefault(note_id, []).append(p)
        elif looks_like_copy(p.name, siblings[p.parent]):
            copies.add(p)
    for paths in by_id.values():
        if len(paths) < 2:
            continue  # 고유한 id: 이름이 어떻든 정본 후보 (리뷰 5-1)
        shaped = [p for p in paths if looks_like_copy(p.name, siblings[p.parent])]
        if len(shaped) < len(paths):
            copies.update(shaped)
    return copies
