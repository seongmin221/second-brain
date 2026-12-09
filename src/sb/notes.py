"""노트 저장소: 모든 노트 변경의 단일 통로 (D76, D79, D80).

LLM은 판단만 하고 JSON op를 돌려준다. 노트 만들기·고치기·옮기기·보관과 고치기 전 내용 보관은 이 모듈이 한다.
트랙 코드는 base/·important/·projects/·archive/ 아래 .md에 직접 쓰지 않는다.
"""
from __future__ import annotations

import json
import math
import os
import random
import re
import string
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union

from sb.conflicts import COPY, UNKNOWN, judge, looks_like_copy
from sb.fsio import atomic_write_text, move
from sb.frontmatter import FrontmatterError, dump, parse, parse_detailed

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
        self.ids: Dict[str, Path] = {}  # id → 정본 파일 (후보가 꼭 하나일 때만)
        self.duplicates: Dict[str, List[Path]] = {}  # 정본 후보가 둘 이상인 id: 고치지 않는다
        self.conflict_copies: List[Path] = []  # 충돌 사본(sb.conflicts.judge가 COPY): 정본이 될 수 없다
        self.copy_kinds: Dict[Path, str] = {}  # 사본 모양 이름의 노트 → COPY·UNKNOWN·SUSPECT (보고용)
        self.files: List[Path] = []  # 마지막 scan이 본 노트 파일 전부
        self.problems: List[str] = []
        self._reserved: Set[str] = set()  # reserve_id로 미리 정한 id
        self._scanned = False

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
        """id → 정본 파일을 정한다 (리뷰 4-2, 5-1, 6-2·3). 사본 모양 이름의 노트는 sb.conflicts.judge로 판정한다.
        정본에서 빠지는 것은 둘뿐이다.
        - COPY(id가 다른 파일과 겹침): 그 파일만 뺀다. 같은 id의 파일이 모두 COPY면 아무것도 빼지 않는다
          (정본 후보가 사라지지 않게. 둘 이상이므로 아래 중복이 된다).
        - UNKNOWN(짝 원본을 읽지 못해 id를 견줄 수 없음): 그 id는 정본을 정할 수 없으므로 duplicates에 둔다.
        후보가 꼭 하나인 id만 ids에 둔다. 둘 이상이면 추측하지 않고 duplicates에 두며, 그 id는 고치지 않는다.
        해석 실패·중복은 problems에 남기고 계속한다."""
        self.ids, self.duplicates, self.conflict_copies, self.problems = {}, {}, [], []
        self.files = self._note_files()
        file_ids: Dict[Path, Optional[str]] = {}
        unreadable: Set[Path] = set()
        for path in self.files:
            try:
                meta, _ = self._read(path)
            except (FrontmatterError, OSError, UnicodeDecodeError) as e:
                file_ids[path] = None
                unreadable.add(path)
                self.problems.append(f"{self.rel(path)}: {e}")
                continue
            note_id = meta.get("id")
            file_ids[path] = None if note_id is None or note_id == "" else str(note_id)
        self.copy_kinds = judge(self.files, file_ids, unreadable)
        by_id: Dict[str, List[Path]] = {}
        for path in self.files:
            if file_ids[path] is not None:
                by_id.setdefault(file_ids[path], []).append(path)  # type: ignore[arg-type]
        for note_id, paths in by_id.items():
            kept = [p for p in paths if self.copy_kinds.get(p) != COPY] or paths
            self.conflict_copies += [p for p in paths if p not in kept]
            unknown = [p for p in paths if self.copy_kinds.get(p) == UNKNOWN]
            if unknown:
                self.duplicates[note_id] = kept
                self.problems.append(f"id {note_id}: 원본을 읽지 못해 충돌 사본인지 알 수 없음, 고치지 않음: "
                                     f"{', '.join(self.rel(p) for p in unknown)}")
            elif len(kept) == 1:
                self.ids[note_id] = kept[0]
            else:
                self.duplicates[note_id] = kept
                self.problems.append(f"id {note_id} 중복, 고치지 않음: {', '.join(self.rel(p) for p in kept)}")
        self.conflict_copies.sort(key=lambda p: self.rel(p))
        self._scanned = True
        return self.ids

    def _dup_error(self, note_id: str) -> OpError:
        paths = ", ".join(self.rel(p) for p in self.duplicates[note_id])
        return OpError(f"중복 id {note_id}: 정본을 정할 수 없어 고치지 않음 ({paths})")

    def get(self, note_id: str) -> Note:
        if note_id in self.duplicates:
            raise self._dup_error(note_id)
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

    # ---- 변경 (모두 self.ids를 갱신하고, 실패하면 노트 파일을 바꾸지 않는다) ----

    def _ensure_scanned(self) -> None:
        if not self._scanned:
            self.scan()

    def _today(self) -> str:
        return self.now.date().isoformat()

    def _new_id(self) -> str:
        alphabet = string.ascii_lowercase + string.digits
        while True:
            note_id = f"{self.now:%Y%m%d}-" + "".join(random.choice(alphabet) for _ in range(4))
            if note_id not in self.ids and note_id not in self.duplicates and note_id not in self._reserved:
                return note_id

    def reserve_id(self) -> str:
        """새 노트 id를 미리 정한다(파일은 쓰지 않음). 2a가 판단을 저장할 때 정해 두고 create(note_id=)로 쓴다.
        그래서 끊긴 뒤 다시 적용해도 같은 노트를 두 번 만들지 않는다 (2a D1)."""
        self._ensure_scanned()
        note_id = self._new_id()
        self._reserved.add(note_id)
        return note_id

    def _free_name(self, folder: Path, stem: str, taken: Set[str]) -> Path:
        """taken(소문자 이름)과 folder 안 파일과 겹치지 않고 충돌 사본 모양도 아닌 이름. 아니면 " (2)", " (3)"…을
        붙인다. iCloud 사본(`… 2.md`)과 헷갈리지 않게 괄호를 쓴다 (리뷰 5-1)."""
        stem = _not_works_copy(stem)
        siblings = _folder_names(folder)
        n = 1
        while True:
            name = stem if n == 1 else f"{stem} ({n})"
            path = folder / f"{name}.md"
            if name.lower() not in taken and not path.exists() and not looks_like_copy(path.name, siblings):
                return path
            n += 1

    def _save_version(self, note_id: str, action: str, path: Path, content: str) -> str:
        folder = self.root / "archive" / "versions" / note_id
        seq = 1
        if folder.is_dir():
            prefix = f"{self.run_id}-"
            for f in folder.iterdir():
                m = re.fullmatch(re.escape(prefix) + r"(\d+)\.json", f.name)
                if m:
                    seq = max(seq, int(m.group(1)) + 1)
        vpath = folder / f"{self.run_id}-{seq}.json"
        atomic_write_text(vpath, json.dumps({
            "v": 1, "note_id": note_id, "run_id": self.run_id, "seq": seq, "action": action,
            "path": self.rel(path), "content": content, "saved_at": self.now.isoformat()},
            ensure_ascii=False, indent=2) + "\n")
        return self.rel(vpath)

    def _load(self, note_id: str) -> Tuple[Note, str]:
        """고칠 노트를 읽는다. 모든 변경(update·move_tier·archive)이 여기를 거친다."""
        if note_id in self.duplicates:
            raise self._dup_error(note_id)
        if note_id not in self.ids:
            raise OpError(f"없는 노트 id: {note_id}")
        path = self.ids[note_id]
        try:
            text = path.read_text(encoding="utf-8")
            meta, body, literal = parse_detailed(text)
        except (FrontmatterError, OSError, UnicodeDecodeError) as e:
            raise OpError(f"노트를 읽지 못함 ({self.rel(path)}): {e}") from e
        if literal:  # 다시 쓰면 사용자가 쓴 맵·리스트가 글로 바뀐다. sb는 frontmatter 타입을 바꿔 쓰지 않는다 (리뷰 6-5)
            msg = (f"지원 밖 frontmatter 모양 ({', '.join(literal)}), 사람이 고친 뒤 다시: {self.rel(path)}")
            self.problems.append(msg)
            raise OpError(msg)
        return Note(note_id, path, meta, body), text

    def _applied(self, action: str, note: Note, path: Path, prev: Optional[Path], version: Optional[str]) -> Applied:
        return Applied(action, note.id, self.rel(path), self.rel(prev) if prev is not None else None, version,
                       path.stem, str(note.meta.get("type", "")))

    def create(self, op: CreateOp, note_id: Optional[str] = None) -> Applied:
        """note_id가 있으면 그 id로 만든다(reserve_id로 미리 정한 것). 이미 있는 id면 OpError."""
        self._ensure_scanned()
        if note_id is not None and (note_id in self.ids or note_id in self.duplicates):
            raise OpError(f"이미 있는 노트 id: {note_id}")
        fields = _create_fields(op)  # 최종 meta에 들어갈 LLM 필드 전체를 한 번에 검사한다 (리뷰 4-6)
        names = self.names()
        if op.type == "project":
            stem = sanitize_title(str(fields.get("project") or ""))
            if not stem:
                raise OpError("project 노트에 쓸 이름(project)이 없음")
            path = project_log_path(self.root, stem)  # 작업 일지는 이름을 바꾸지 않는다 (리뷰 6-4)
            if stem.lower() in names or path.exists():  # type: ignore[union-attr]
                raise OpError(f"이미 있는 작업 일지 (update를 써야 함): {self.rel(path)}")
        else:
            stem = sanitize_title(op.title)
            if not stem:
                raise OpError(f"파일 이름으로 쓸 수 없는 title: {op.title!r}")
            path = self._free_name(self.root / "base", stem, names)
        if note_id is None:
            note_id = self._new_id()
        today = self._today()
        meta = {"id": note_id, "tier": "base", "created": today, "modified": today,
                **{k: v for k, v in fields.items() if v is not None}}  # 스크립트 필드 + 검사한 필드뿐
        text = _dump_op(meta, op.body)
        atomic_write_text(path, text)
        self.ids[note_id] = path
        return self._applied("create", Note(note_id, path, meta, op.body), path, None, None)

    def update(self, op: UpdateOp) -> Applied:
        self._ensure_scanned()
        note, text = self._load(op.id)
        if self._in_archive(note.path):  # 보관된 노트는 고치지 않는다. 되돌리려면 restore (리뷰 4-2)
            raise OpError(f"보관된 노트는 고치지 않음: {self.rel(note.path)}")
        note_type = note.meta.get("type")
        if str(note_type) not in ALLOWED_FIELDS:
            raise OpError(f"모르는 type의 노트는 고치지 않음: {note_type!r}")
        changes = _check_fields(str(note_type), op.meta, creating=False)
        meta = dict(note.meta)
        for k, v in changes.items():
            if v is None:
                meta.pop(k, None)
            else:
                meta[k] = v
        meta["modified"] = self._today()
        body = note.body if op.body is None else op.body
        new_text = _dump_op(meta, body)
        version = self._save_version(note.id, "update", note.path, text)
        atomic_write_text(note.path, new_text)
        return self._applied("update", Note(note.id, note.path, meta, body), note.path, None, version)

    def _in_archive(self, path: Path) -> bool:
        return self.rel(path).split("/", 1)[0] == "archive"

    @staticmethod
    def _move_then_write(src: Path, dst: Path, text: str) -> None:
        """옮긴 뒤 쓴다. 옮기기가 실패하면 아무것도 바뀌지 않고, 쓰기가 실패하면 원래 자리로 되돌린다 (리뷰 1-7)."""
        move(src, dst)
        try:
            atomic_write_text(dst, text)
        except BaseException:
            try:
                move(dst, src)
            except OSError:
                pass
            raise

    def move_tier(self, note_id: str, to_tier: str) -> Applied:
        self._ensure_scanned()
        if to_tier not in TIERS:
            raise OpError(f"모르는 계층: {to_tier!r}")
        note, text = self._load(note_id)
        if note.meta.get("type") == "project":
            raise OpError("작업 일지(project)는 계층을 옮기지 않음")
        if self._in_archive(note.path):
            raise OpError(f"보관된 노트는 계층을 옮기지 않음: {self.rel(note.path)}")
        parts = self.rel(note.path).split("/")
        if parts[0] not in TIERS:  # 지금 계층은 rel 경로의 첫 조각이다 (리뷰 2-8)
            raise OpError(f"계층 폴더 밖의 노트는 옮기지 않음: {self.rel(note.path)}")
        if parts[0] == to_tier:
            raise OpError(f"이미 {to_tier}에 있음: {self.rel(note.path)}")
        dst = self.root.joinpath(to_tier, *parts[1:])  # 하위 경로를 유지한다
        if dst.exists():
            raise OpError(f"옮길 곳에 이미 파일이 있음: {self.rel(dst)}")
        meta = {**note.meta, "tier": to_tier, "modified": self._today()}
        new_text = _dump_op(meta, note.body)  # 바꾸기 전에 쓸 글을 만든다: 실패하면 아무것도 바뀌지 않는다
        version = self._save_version(note.id, "move_tier", note.path, text)
        self._move_then_write(note.path, dst, new_text)
        self.ids[note.id] = dst
        return self._applied("move_tier", Note(note.id, dst, meta, note.body), dst, note.path, version)

    def archive(self, note_id: str, reason: str) -> Applied:
        self._ensure_scanned()
        if reason not in ARCHIVE_REASONS:
            raise OpError(f"보관 사유는 {ARCHIVE_REASONS} 중 하나: {reason!r}")
        note, text = self._load(note_id)
        if self._in_archive(note.path):
            raise OpError(f"이미 보관됨: {self.rel(note.path)}")
        dst = self._free_name(self.root / "archive", note.path.stem, set())
        meta = {**note.meta, "archived_at": self._today(), "archived_reason": reason}
        new_text = _dump_op(meta, note.body)
        version = self._save_version(note.id, "archive", note.path, text)
        self._move_then_write(note.path, dst, new_text)
        self.ids[note.id] = dst
        return self._applied("archive", Note(note.id, dst, meta, note.body), dst, note.path, version)

    def restore(self, version: str) -> Applied:
        """고치기 전 내용(archive/versions/…json)을 그 경로에 되돌린다. 옮겼던 노트면 지금 파일을 지운다."""
        self._ensure_scanned()
        vpath = self.root / version
        try:
            saved = json.loads(vpath.read_text(encoding="utf-8"))
            note_id, rel_path, content = saved["note_id"], saved["path"], saved["content"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise OpError(f"보관본을 읽지 못함 ({version}): {e}") from e
        target = (self.root / rel_path)
        if not _inside(self.root, target):
            raise OpError(f"보관본 경로가 저장소 밖: {rel_path}")
        if note_id in self.duplicates:
            raise self._dup_error(note_id)
        current = self.ids.get(note_id)
        if target.exists() and target != current:
            try:
                other = parse(target.read_text(encoding="utf-8"))[0].get("id")
            except (FrontmatterError, OSError, UnicodeDecodeError):
                other = None
            if other is None or str(other) != note_id:
                raise OpError(f"되돌릴 경로에 다른 파일이 있음: {rel_path}")
        try:
            meta, body = parse(content)
        except FrontmatterError as e:
            raise OpError(f"보관본 내용을 해석하지 못함: {e}") from e
        new_version = None
        if current is not None and current.exists():
            new_version = self._save_version(note_id, "restore", current, current.read_text(encoding="utf-8"))
        atomic_write_text(target, content)
        if current is not None and current != target and current.exists():
            current.unlink()
        self.ids[note_id] = target
        return self._applied("restore", Note(note_id, target, meta, body), target, current, new_version)

    def apply(self, ops: list) -> Tuple[List[Applied], List[str]]:
        """LLM op(dict) 목록을 하나씩 적용한다. 한 op의 OpError는 "<번호>: <이유>"로 남기고 계속한다.
        쓰기 OSError(디스크·드라이브 문제)는 다음 op도 실패할 가능성이 크므로 남은 op를 하지 않고 멈춘다.
        이미 적용한 것을 잃지 않게 ApplyAborted(applied, errors)로 알린다. 부르는 쪽은 applied를 보고에 넣고
        다시 낸다(단계 실패) (리뷰 3-8)."""
        applied: List[Applied] = []
        errors: List[str] = []
        for i, obj in enumerate(ops, 1):
            try:
                op = parse_op(obj)
                applied.append(self.create(op) if isinstance(op, CreateOp) else self.update(op))
            except OpError as e:
                errors.append(f"{i}: {e}")
            except OSError as e:
                errors.append(f"{i}: {type(e).__name__}: {e}")
                if i < len(ops):
                    errors.append(f"{i + 1}–{len(ops)}: 앞 쓰기 실패로 하지 않음")
                raise ApplyAborted(applied, errors) from e
        return applied, errors


def _inside(root: Path, path: Path) -> bool:
    try:
        Path(os.path.normpath(str(path))).relative_to(root)
        return True
    except ValueError:
        return False


# ---- LLM op ----

SCRIPT_FIELDS = ("id", "tier", "created", "modified", "archived_at", "archived_reason")
TYPES = ("fact", "howto", "lesson", "principle", "reference", "correction", "rejected", "observation", "pattern",
         "project")
TIERS = ("base", "important")
ARCHIVE_REASONS = ("대체", "미사용", "모순", "제외")  # D44, D76

# 설계 "노트 스키마" 표에서 SCRIPT_FIELDS를 뺀 것
_GENERAL = ("type", "summary", "tags", "supersedes", "keywords", "source", "pinned")
ALLOWED_FIELDS: Dict[str, Tuple[str, ...]] = {
    **{t: _GENERAL for t in ("fact", "howto", "lesson", "principle", "reference", "rejected")},
    # 교정의 근거 세션: 장기 승급 문턱 "같은 교정이 다른 세션에서 한 번 더"(D74)를 센다 (2c 결정 4). 필수는 아니다
    "correction": _GENERAL + ("sessions",),
    "observation": ("type", "summary", "kind", "project", "sessions", "signals", "explicit", "supports", "weight"),
    "pattern": ("type", "summary", "tags", "supersedes", "keywords", "pinned", "kind", "evidence",
                "counter_evidence", "confidence"),
    "project": ("type", "summary", "project"),
}
_ALL_FIELDS = sorted({k for v in ALLOWED_FIELDS.values() for k in v})
# type별 필수 필드: create 때 꼭 있어야 하고 update로 지우거나 비울 수 없다 (리뷰 6-9). 모든 노트의 type·summary,
# 그리고 경로가 되는 작업 일지의 project. 설계 "노트 스키마" 표의 나머지 필드는 type이 가질 수 있는 필드다.
_COMMON_REQUIRED = ("type", "summary")
REQUIRED_FIELDS: Dict[str, Tuple[str, ...]] = {t: _COMMON_REQUIRED + (("project",) if t == "project" else ())
                                               for t in ALLOWED_FIELDS}


class OpError(Exception):
    pass


class ApplyAborted(Exception):
    """apply 중 쓰기 OSError로 멈춤. applied는 이미 적용한 것, errors는 번호별 이유."""

    def __init__(self, applied: List["Applied"], errors: List[str]):
        super().__init__(errors[-1] if errors else "적용을 멈춤")
        self.applied = applied
        self.errors = errors


def _dump_op(meta: dict, body: str) -> str:
    """노트 글을 만드는 유일한 길. NoteStore의 모든 노트 쓰기(create·update·move_tier·archive)가 거친다.
    dump의 ValueError(쓸 수 없는 값)는 그 op만의 문제이므로 OpError로 바꾼다 (리뷰 3-8, 4-4)."""
    try:
        return dump(meta, body)
    except ValueError as e:
        raise OpError(str(e)) from e


@dataclass
class CreateOp:
    type: str
    title: str
    summary: str
    body: str
    meta: dict
    reason: str
    project: Optional[str] = None


@dataclass
class UpdateOp:
    id: str
    meta: dict  # 바꿀 키만. 값이 None이면 그 키를 지운다
    body: Optional[str]
    reason: str


@dataclass
class Applied:
    action: str
    note_id: str
    path: str  # 저장소 기준 상대 경로
    prev_path: Optional[str]
    version: Optional[str]
    title: str
    type: str


_SCALAR = {"type": ["string", "number", "integer", "boolean", "null"]}
_META_SCHEMA = {"type": "object", "additionalProperties": {"anyOf": [_SCALAR, {"type": "array", "items": _SCALAR}]}}
OP_SCHEMA: dict = {"anyOf": [
    {"type": "object", "additionalProperties": False,
     "required": ["op", "type", "title", "summary", "body", "meta", "reason"],
     "properties": {"op": {"type": "string", "enum": ["create"]}, "type": {"type": "string", "enum": list(TYPES)},
                    "title": {"type": "string"}, "summary": {"type": "string"}, "body": {"type": "string"},
                    "meta": _META_SCHEMA, "reason": {"type": "string"},
                    "project": {"type": ["string", "null"],
                                "description": "project·observation type에만 쓴다. 다른 type이면 null"}}},
    {"type": "object", "additionalProperties": False,
     "required": ["op", "id", "meta", "body", "reason"],
     "properties": {"op": {"type": "string", "enum": ["update"]}, "id": {"type": "string"},
                    "meta": _META_SCHEMA, "body": {"type": ["string", "null"]}, "reason": {"type": "string"}}},
]}

_FORBIDDEN_CHARS = re.compile(r'[/\\:*?"<>|#^\[\]\x00-\x1f\x7f]')


def _folder_names(folder: Path) -> Set[str]:
    try:
        return set(os.listdir(folder))
    except OSError:
        return set()


def _not_works_copy(stem: str) -> str:
    """WORKS 사본 모양(`Conflict_…`)은 이름 앞을 `Conflict `로 바꾼다. 괄호를 붙여도 사본 모양이 남기 때문이다."""
    return "Conflict " + stem[len("Conflict_"):] if stem.startswith("Conflict_") else stem


def project_log_path(brain_root: Path, project: str) -> Optional[Path]:
    """작업 일지 경로 `projects/<project>.md`를 정하는 유일한 곳 (리뷰 6-4). SessionStart hook(읽기·캐시)과
    NoteStore.create(쓰기)가 같이 쓴다. 이름은 바꾸지 않는다(충돌 사본 모양이어도. 고유한 id면 정본이고 보고에서
    "의심"으로만 보인다). 파일 이름으로 쓸 수 없는 글자만 sanitize_title로 고친다. 그러고 남는 이름이 없으면 None."""
    stem = sanitize_title(project)
    return Path(brain_root) / "projects" / f"{stem}.md" if stem else None


def sanitize_title(title: str) -> str:
    """금지 문자·제어 문자를 공백으로, 공백을 하나로, 앞뒤 공백과 점을 다듬고 80자에서 자른다.
    두 번 적용해도 같다(멱등): 작업 일지 경로를 만드는 쪽과 읽는 쪽이 같은 이름을 얻는다 (carryover nit 5)."""
    s = _FORBIDDEN_CHARS.sub(" ", str(title))
    s = re.sub(r"\s+", " ", s).strip(" .")
    return s[:80].rstrip(" .")


def _check_value(key: str, v: object) -> None:
    ok = (str, int, float, bool, type(None))
    if isinstance(v, list):
        if not all(isinstance(x, ok) and not isinstance(x, list) for x in v):
            raise OpError(f"meta.{key}: 리스트 안에는 글·숫자·참거짓만")
        for x in v:
            _check_value(key, x)
    elif not isinstance(v, ok):
        raise OpError(f"meta.{key}: 쓸 수 없는 값 ({type(v).__name__})")
    elif isinstance(v, float) and not math.isfinite(v):
        raise OpError(f"meta.{key}: 유한한 수가 아님 ({v!r})")


def _missing(key: str, v: object) -> bool:
    """필수 필드가 비었는가. project는 파일 이름이 되므로 sanitize_title 뒤에 남는 글이 있어야 한다."""
    if v is None or (isinstance(v, str) and not v.strip()):
        return True
    return key == "project" and not sanitize_title(str(v))


def _check_fields(note_type: Optional[str], fields: object, *, creating: bool) -> dict:
    """LLM이 정하는 노트 필드를 검사하는 유일한 곳 (리뷰 4-6). create는 최상위 필드(type·summary·project)까지
    합친 최종 필드를, update는 바꿀 필드를 넘긴다. note_type이 None이면(모양만 보는 parse_op update) 모든 type의
    필드를 허용 범위로 본다. 검사를 지난 필드를 새 dict로 돌려준다.
    값이 None이면 "값 없음"이다(리뷰 5-2): create에서는 그 키를 두지 않고, update에서는 그 키를 지운다.
    create와 update가 같은 순서로 본다 (리뷰 6-8): 스크립트 필드와 type 변경은 값이 없어도 거부하고, type별 필수
    필드(REQUIRED_FIELDS)는 지우거나 비울 수 없다 (리뷰 6-9). 그 type에 없는 키의 None은 쓸 것도 지울 것도 없어 뺀다."""
    if not isinstance(fields, dict):
        raise OpError("meta가 객체가 아님")
    if note_type is not None and note_type not in ALLOWED_FIELDS:
        raise OpError(f"모르는 type: {note_type!r}")
    allowed = ALLOWED_FIELDS[note_type] if note_type is not None else tuple(_ALL_FIELDS)
    required = REQUIRED_FIELDS[note_type] if note_type is not None else _COMMON_REQUIRED
    out = {}
    for k, v in fields.items():
        if k in SCRIPT_FIELDS:
            raise OpError(f"스크립트 전용 필드: {k}")
        if k == "type" and (not creating or v != note_type):
            raise OpError("type은 바꿀 수 없음")
        if k in required and _missing(k, v):
            raise OpError(f"{note_type or ''} 노트의 필수 필드 {k}는 지우거나 비울 수 없음".lstrip())
        if v is None and (creating or k not in allowed):
            continue
        if k not in allowed:
            raise OpError(f"{note_type or '이'} 노트에 쓸 수 없는 필드: {k}")
        _check_value(k, v)
        out[k] = v
    return out


def _create_fields(op: "CreateOp") -> dict:
    """create의 최종 LLM 필드: 최상위 type·summary·project + meta. 같은 필드를 두 곳에 두지 못한다."""
    if not isinstance(op.meta, dict):
        raise OpError("meta가 객체가 아님")
    # meta의 None은 "값 없음"이라 최상위 값을 덮지 않고 op를 거부하지도 않는다 (carryover important 2)
    meta = {k: v for k, v in op.meta.items() if not (k in ("type", "summary") and v is None)}
    for k in ("type", "summary"):
        if k in meta:
            raise OpError(f"{k}는 meta가 아니라 최상위에 둔다")
    fields = {"type": op.type, "summary": op.summary, **meta}
    if op.project is not None:
        if op.meta.get("project") not in (None, op.project):
            raise OpError("project가 최상위와 meta에 다르게 있음")
        fields["project"] = op.project
    fields = _check_fields(op.type, fields, creating=True)
    for k in REQUIRED_FIELDS.get(op.type, ()):
        if k not in fields:
            raise OpError(f"{op.type} 노트의 필수 필드 {k}가 없음")
    return fields


def _str_field(obj: dict, key: str, blank_ok: bool = True) -> str:
    v = obj.get(key)
    if not isinstance(v, str):
        raise OpError(f"{key}가 글이 아님")
    if not blank_ok and not v.strip():
        raise OpError(f"{key}가 비어 있음")
    return v


def _blank(v: object) -> bool:
    return isinstance(v, str) and not v.strip()


def _normalize_blanks(obj: dict) -> dict:
    """LLM 출력의 빈 값 규칙 (리뷰 5-2). parse_op 입구 한 곳에서만 한다.
    선택 필드의 빈 글(""·공백만)은 None(값 없음)이다: 최상위 project와 meta의 글 값. meta 리스트 안의 빈 글
    항목은 뺀다. 필수 글(title·summary·id)은 그대로 두어 비어 있으면 거부하고, body·reason은 빈 글도 값이다."""
    out = dict(obj)
    if _blank(out.get("project")):
        out["project"] = None
    meta = out.get("meta")
    if isinstance(meta, dict):
        out["meta"] = {k: (None if _blank(v) else [x for x in v if not _blank(x)] if isinstance(v, list) else v)
                       for k, v in meta.items()}
    return out


def parse_op(obj: object) -> Union[CreateOp, UpdateOp]:
    """모양·type·허용 키·SCRIPT_FIELDS·빈 title/summary를 검사한다. 노트 id가 있는지는 적용할 때 본다."""
    if not isinstance(obj, dict):
        raise OpError("op가 객체가 아님")
    obj = _normalize_blanks(obj)
    kind = obj.get("op")
    if kind == "create":
        extra = set(obj) - {"op", "type", "title", "summary", "body", "meta", "reason", "project"}
        if extra:
            raise OpError(f"모르는 키: {sorted(extra)}")
        note_type = obj.get("type")
        if note_type not in TYPES:
            raise OpError(f"모르는 type: {note_type!r}")
        project = obj.get("project")
        if project is not None and not isinstance(project, str):
            raise OpError("project가 글이 아님")
        meta = obj.get("meta") if obj.get("meta") is not None else {}  # 값 없음 처리는 _check_fields가 한다 (리뷰 6-8)
        op = CreateOp(note_type, _str_field(obj, "title", False), _str_field(obj, "summary", False),
                      _str_field(obj, "body"), meta, _str_field(obj, "reason"), project)
        _create_fields(op)
        if not sanitize_title(op.title):
            raise OpError(f"파일 이름으로 쓸 수 없는 title: {op.title!r}")
        return op
    if kind == "update":
        extra = set(obj) - {"op", "id", "meta", "body", "reason"}
        if extra:
            raise OpError(f"모르는 키: {sorted(extra)}")
        note_id = _str_field(obj, "id", False)
        meta = _check_fields(None, obj.get("meta") if obj.get("meta") is not None else {}, creating=False)
        body = obj.get("body")
        if body is not None and not isinstance(body, str):
            raise OpError("body가 글이 아님")
        return UpdateOp(note_id, meta, body, _str_field(obj, "reason"))
    raise OpError(f"모르는 op: {kind!r}")
