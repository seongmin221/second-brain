"""노트 저장소: 모든 노트 변경의 단일 통로 (D76, D79, D80).

LLM은 판단만 하고 JSON op를 돌려준다. 노트 만들기·고치기·옮기기·보관과 고치기 전 내용 보관은 이 모듈이 한다.
트랙 코드는 base/·important/·projects/·archive/ 아래 .md에 직접 쓰지 않는다.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Set

from sb.frontmatter import FrontmatterError, parse

NOTE_DIRS = ("base", "important", "projects", "archive")
_SKIP_UNDER = (("archive", "inbox"), ("archive", "versions"))


@dataclass
class Note:
    id: str
    path: Path  # 절대 경로
    meta: dict
    body: str


def _hidden(name: str) -> bool:
    return name.startswith(".")


class NoteStore:
    def __init__(self, brain_root: Path, run_id: str, now: datetime):
        self.root = Path(brain_root)
        self.run_id = run_id
        self.now = now
        self.ids: Dict[str, Path] = {}
        self.problems: List[str] = []

    # ---- 읽기 ----

    def rel(self, path: Path) -> str:
        return Path(path).relative_to(self.root).as_posix()

    def _note_files(self) -> List[Path]:
        out = []
        for top in NOTE_DIRS:
            base = self.root / top
            if not base.is_dir():
                continue
            for dirpath, dirnames, files in os.walk(str(base)):
                here = Path(dirpath)
                parts = here.relative_to(self.root).parts
                dirnames[:] = [d for d in dirnames if not _hidden(d)
                               and (parts + (d,))[:2] not in _SKIP_UNDER]
                out += [here / f for f in files if f.endswith(".md") and not _hidden(f)]
        return sorted(out, key=lambda p: self.rel(p))

    def _read(self, path: Path) -> tuple:
        return parse(path.read_text(encoding="utf-8"))

    def scan(self) -> Dict[str, Path]:
        """frontmatter에 id가 있는 노트를 찾는다. 해석 실패·id 중복은 problems에 남기고 계속한다."""
        self.ids, self.problems = {}, []
        for path in self._note_files():
            try:
                meta, _ = self._read(path)
            except (FrontmatterError, OSError, UnicodeDecodeError) as e:
                self.problems.append(f"{self.rel(path)}: {e}")
                continue
            note_id = meta.get("id")
            if note_id is None or note_id == "":
                continue
            note_id = str(note_id)
            if note_id in self.ids:
                self.problems.append(f"{self.rel(path)}: id {note_id} 중복 (쓰는 쪽: {self.rel(self.ids[note_id])})")
                continue
            self.ids[note_id] = path
        return self.ids

    def get(self, note_id: str) -> Note:
        path = self.ids[note_id]  # 없으면 KeyError
        meta, body = self._read(path)
        return Note(note_id, path, meta, body)

    def names(self) -> Set[str]:
        """vault 전체 .md 파일 이름(소문자, 확장자 뺌). archive/versions·숨김 폴더는 뺀다."""
        names: Set[str] = set()
        for dirpath, dirnames, files in os.walk(str(self.root)):
            parts = Path(dirpath).relative_to(self.root).parts
            dirnames[:] = [d for d in dirnames if not _hidden(d) and (parts + (d,))[:2] != ("archive", "versions")]
            names.update(f[:-3].lower() for f in files if f.endswith(".md") and not _hidden(f))
        return names
