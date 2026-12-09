"""클라우드 충돌 사본 판정 (D14, D61, 리뷰 4-2, 5-1, 6-2·3).

루틴(찾아 알리기)과 NoteStore(정본 고르기)가 judge 하나를 같이 쓴다.

이름 모양(looks_like_copy):
- iCloud: `a 2.md`는 같은 폴더에 원본 이름 `a.md`가 있을 때만.
- WORKS 드라이브: `Conflict_`로 시작하는 이름(원본 이름을 알 수 없다).

이름만으로는 사본을 가릴 수 없다(`Python.md` 옆의 정상 노트 `Python 3.md`, 두 기기가 같은 제목으로 따로 만든
`X.md`·`X 2.md`). 그래서 사본 모양 이름의 노트마다 id로 판정한다(judge).
- COPY: 같은 id의 다른 파일이 있다. 노트의 충돌 사본은 원본을 복사한 것이라 id가 같다. 정본에서 뺀다.
- UNKNOWN: 원본일 수 있는 파일(original_candidates)을 읽지 못해 id를 견줄 수 없다. 정본을 정할 수 없으므로 그 id는
  고치지 않는다. WORKS 사본은 원본 이름을 모르므로 같은 폴더에 읽지 못한 파일이 하나라도 있으면 UNKNOWN이다.
- SUSPECT: id가 다르거나 없다. 둘 다 정본이다(같은 지식이 둘로 남은 것을 합치는 일은 2a·2c의 몫).
보고는 이 셋을 모두 남긴다(COPY는 "충돌 사본", 나머지는 "충돌 사본 의심").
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


COPY, UNKNOWN, SUSPECT = "copy", "unknown", "suspect"


def original_name(name: str, siblings: Collection[str]) -> Optional[str]:
    """iCloud 사본 모양이면 같은 폴더의 원본 이름. 아니면(또는 WORKS 사본이면) None."""
    m = _ICLOUD_COPY.match(name)
    if not m:
        return None
    orig = f"{m.group('stem')}{m.group('ext') or ''}"
    return orig if orig in siblings else None


def original_candidates(path: Path, siblings: Collection[str]) -> List[Path]:
    """사본 모양 파일의 원본일 수 있는 파일들 (carryover important 1). iCloud는 원본 이름 하나다. WORKS(`Conflict_`)는
    원본 이름을 알 수 없으므로 같은 폴더의 다른 파일 전부다. 그중 하나라도 읽지 못하면 사본인지 판정할 수 없다."""
    orig = original_name(path.name, siblings)
    if orig is not None:
        return [path.parent / orig]
    if _WORKS_COPY.match(path.name):
        return [path.parent / n for n in sorted(siblings) if n != path.name]
    return []


def judge(files: Sequence[Path], ids: Mapping[Path, Optional[str]], unreadable: Collection[Path]) -> Dict[Path, str]:
    """사본 모양 이름의 파일마다 COPY·UNKNOWN·SUSPECT. ids는 파일 → id(없으면 None), unreadable은 읽지 못한 파일.
    siblings는 files에서 폴더별로 만든다."""
    siblings: Dict[Path, Set[str]] = {}
    for p in files:
        siblings.setdefault(p.parent, set()).add(p.name)
    count: Dict[str, int] = {}
    for p in files:
        if ids.get(p):
            count[ids[p]] = count.get(ids[p], 0) + 1  # type: ignore[index]
    out: Dict[Path, str] = {}
    for p in files:
        if not looks_like_copy(p.name, siblings[p.parent]):
            continue
        note_id = ids.get(p)
        if note_id and count[note_id] > 1:
            out[p] = COPY
        elif any(c in unreadable for c in original_candidates(p, siblings[p.parent])):
            out[p] = UNKNOWN
        else:
            out[p] = SUSPECT
    return out
