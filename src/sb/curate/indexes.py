"""인덱스와 뷰 재생성 (루틴 9단계, D23, D24, D34, D72, D81).

노트에서 다시 계산하는 순수 함수다. 내용이 바뀐 파일만 쓴다(다시 돌아도 같은 결과, iCloud 업로드·충돌을 줄임).
- base/index.md: 단기기억(base/·projects/) 노트 목록. type 묶음마다 `- [[제목]] — summary`.
- important/index.md: 장기기억. 패턴·교정은 "Claude가 적용할 때" 본문을, 지식은 한 줄 요약을 넣는다(D72).
  SessionStart가 이 글을 컨텍스트에 넣으므로 줄·글자 상한 안에 맞춘다(D81). 넘으면 본문이 긴 항목부터 한 줄로 줄이고,
  그래도 넘치면 그대로 쓴다(SessionStart가 잘라 넣고 경고). 강등 질문은 7단계가 만든다.
- topics/<태그>.md: 태그마다 노트 목록. views/*.base: Obsidian Bases 뷰(고정 내용).
목록 파일은 노트가 아니다(frontmatter 없음). 2c가 fsio로 직접 쓰고(2c 공통 파일 변경 2), 그 자리에 id 있는 노트가
있으면 덮어쓰지 않는다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from sb.curate.decisions import read_decisions
from sb.curate.facts import folder, load_notes, note_type
from sb.frontmatter import FrontmatterError, parse
from sb.fsio import atomic_write_text
from sb.notes import Note, NoteStore, sanitize_title
from sb.routine import RunContext, StepResult
from sb.session_start import CONTEXT_LIMIT, OFF_LINE, SB_GUIDE

# 설치기(sb.install._SEEDS)가 처음 만드는 머리와 같다
BASE_HEAD = "# 단기기억\n\n<!-- 중앙 루틴이 만든다. 손으로 고치지 않는다 (D22). -->\n"
IMPORTANT_HEAD = "# 장기기억\n\n<!-- 중앙 루틴이 만든다. 손으로 고치지 않는다 (D22). -->\n"
INDEX_HEADER = "\n\n## 장기기억\n"  # SessionStart가 장기기억 앞에 붙이는 머리
STATE_LINES = 20  # 작업 일지 "현재 상태" 몫 (D81: 둘을 합쳐 200줄)
STATE_CHARS = 1500
INDEX_LINES = 200 - STATE_LINES
INDEX_CHARS = CONTEXT_LIMIT - len(SB_GUIDE) - len(OFF_LINE) - len(INDEX_HEADER) - STATE_CHARS
LINES_STEP = 20  # "상한 늘리기" 한 번
ITEM_CHARS = 600  # 장기 인덱스에 본문을 넣는 항목 하나

GROUPS = (  # 보고와 같은 묶음 순서
    ("관찰", ("observation",)),
    ("패턴", ("pattern",)),
    ("지식", ("fact", "howto", "lesson", "principle", "reference")),
    ("교정", ("correction",)),
    ("기각", ("rejected",)),
    ("일지", ("project",)),
)
BODY_TYPES = ("pattern", "correction")  # 장기 인덱스에 본문을 넣는 type (D72: 패턴·작업 방식·교정)
_APPLY = re.compile(r"^## Claude가 적용할 때\s*$", re.M)

VIEWS: Dict[str, str] = {
    "장기기억": 'file.inFolder("important")',
    "단기기억": 'file.inFolder("base")',
    "관찰": 'type == "observation"',
    "패턴": 'type == "pattern"',
    "작업 일지": 'file.inFolder("projects")',
    "보관": 'file.inFolder("archive")',
}


def _view(name: str, condition: str) -> str:
    return (f"# 루틴이 만든다. 손으로 고치지 않는다 (D22).\nfilters:\n  and:\n    - {condition}\n"
            f"    - file.ext == \"md\"\n    - file.name != \"index\"\nviews:\n  - type: table\n    name: {name}\n"
            f"    order:\n      - file.name\n      - type\n      - summary\n      - modified\n")


def group_label(note_type_: str) -> str:
    for label, types in GROUPS:
        if note_type_ in types:
            return label
    return "기타"


def _one_line(text: object) -> str:
    return " ".join(str(text or "").split())


def _summary_line(note: Note, bullet: str = "- ") -> str:
    return f"{bullet}[[{note.path.stem}]] — {_one_line(note.meta.get('summary'))}"


def lines_cap(raised: int) -> int:
    return INDEX_LINES + LINES_STEP * raised


# ---- 장기 인덱스 ----

def apply_text(note: Note) -> str:
    """장기 인덱스에 넣을 본문: 패턴은 "## Claude가 적용할 때" 절, 없으면(교정 등) 본문. ITEM_CHARS에서 자른다."""
    body = note.body or ""
    m = _APPLY.search(body)
    if m:
        rest = body[m.end():]
        nxt = re.search(r"^## ", rest, re.M)
        body = rest[:nxt.start()] if nxt else rest
    lines = [l.rstrip() for l in body.strip("\n").splitlines() if l.strip()]
    text = "\n".join(lines)
    return text if len(text) <= ITEM_CHARS else text[:ITEM_CHARS - 1].rstrip() + "…"


def _order(notes: List[Note]) -> List[Note]:
    return sorted(notes, key=lambda n: (n.meta.get("pinned") is not True, n.path.stem.lower()))


def _render_important(notes: List[Note], short: set) -> str:
    bodied = [n for n in _order(notes) if note_type(n) in BODY_TYPES]
    plain = [n for n in _order(notes) if note_type(n) not in BODY_TYPES]
    out = [IMPORTANT_HEAD.rstrip("\n")]
    if bodied:
        out += ["", "## 나에 대한 패턴·교정"]
        for n in bodied:
            text = "" if n.id in short else apply_text(n)
            out.append(f"- **[[{n.path.stem}]]**: {_one_line(n.meta.get('summary'))}")
            out += [f"  {line}" for line in text.splitlines()]
    if plain:
        out += ["", "## 지식"] + [_summary_line(n) for n in plain]
    return "\n".join(out) + "\n"


def measure(text: str) -> Tuple[int, int]:
    """SessionStart가 넣는 모양(rstrip 뒤 줄들)으로 잰 (줄 수, 글자 수)."""
    lines = text.rstrip("\n").splitlines()
    return len(lines), len("\n".join(lines))


def render_important(notes: List[Note], lines_limit: int, chars_limit: int = INDEX_CHARS) -> Tuple[str, bool]:
    """(글, 상한 안인가). 넘으면 본문이 긴 항목부터 요약 한 줄로 줄인다 ("긴 항목을 줄인다", D40·D81)."""
    short: set = set()
    longest = sorted((n for n in notes if note_type(n) in BODY_TYPES and apply_text(n)),
                     key=lambda n: (-len(apply_text(n)), n.id))
    text = _render_important(notes, short)
    for n in longest:
        lines, chars = measure(text)
        if lines <= lines_limit and chars <= chars_limit:
            break
        short.add(n.id)
        text = _render_important(notes, short)
    lines, chars = measure(text)
    return text, lines <= lines_limit and chars <= chars_limit


def important_notes(store: NoteStore, notes: Dict[str, Note]) -> List[Note]:
    return [n for n in notes.values() if folder(store, n) == "important"]


def important_fits(notes: List[Note], raised: int) -> bool:
    return render_important(notes, lines_cap(raised))[1]


# ---- 쓰기 ----

def _is_note(path: Path) -> bool:
    """덮어쓰면 안 되는 노트인가. 읽지 못한 파일은 노트일 수 있으므로 노트로 본다(덮어쓰지 않음).
    routine.find_conflicts의 판정(읽지 못함 → 노트일 수 있음)과 같다 (리뷰 1 묶음 X)."""
    try:
        meta, _ = parse(path.read_text(encoding="utf-8"))
    except (FrontmatterError, OSError, UnicodeDecodeError):
        return True
    return meta.get("id") not in (None, "")


@dataclass
class Written:
    changed: List[str]
    refused: List[str]


def write_generated(root: Path, rel: str, text: str, out: Written) -> None:
    """내용이 다를 때만 쓴다. 그 자리에 id 있는 노트가 있으면 덮어쓰지 않는다."""
    path = Path(root) / rel
    try:
        if path.read_text(encoding="utf-8") == text:
            return
    except (OSError, UnicodeDecodeError):
        pass
    if path.exists() and _is_note(path):
        out.refused.append(rel)
        return
    atomic_write_text(path, text)
    out.changed.append(rel)


def write_important(store: NoteStore, notes: Dict[str, Note], raised: int, out: Optional[Written] = None) -> bool:
    """장기 인덱스를 다시 쓴다(처리기도 쓴다). 상한 안이면 True."""
    out = out if out is not None else Written([], [])
    text, fits = render_important(important_notes(store, notes), lines_cap(raised))
    write_generated(store.root, "important/index.md", text, out)
    return fits


def render_base(store: NoteStore, notes: Dict[str, Note]) -> str:
    short = [n for n in notes.values() if folder(store, n) in ("base", "projects")]
    out = [BASE_HEAD.rstrip("\n")]
    for label in [g for g, _ in GROUPS] + ["기타"]:
        group = sorted((n for n in short if group_label(note_type(n)) == label), key=lambda n: n.path.stem.lower())
        if group:
            out += ["", f"## {label}"] + [_summary_line(n) for n in group]
    return "\n".join(out) + "\n"


def topic_files(store: NoteStore, notes: Dict[str, Note]) -> Dict[str, str]:
    """topics/<태그>.md → 글. 보관 안 된 노트의 tags(소문자로 묶음)."""
    by_tag: Dict[str, List[Note]] = {}
    for n in notes.values():
        if folder(store, n) == "archive":
            continue
        tags = n.meta.get("tags")
        for tag in tags if isinstance(tags, list) else [tags] if isinstance(tags, str) else []:
            key = str(tag).strip().lstrip("#").lower()
            if key:
                by_tag.setdefault(key, []).append(n)
    out: Dict[str, str] = {}
    for tag, group in sorted(by_tag.items()):
        name = sanitize_title(tag)
        if not name:
            continue
        lines = [f"# {tag}", "", "<!-- 루틴이 만든다. 손으로 고치지 않는다 (D22). -->", ""]
        lines += [_summary_line(n) for n in sorted(group, key=lambda n: n.path.stem.lower())]
        out[f"topics/{name}.md"] = "\n".join(lines) + "\n"
    return out


def rebuild(store: NoteStore, cfg_raised: int, log=None) -> Tuple[Written, bool]:
    notes = load_notes(store, log)
    out = Written([], [])
    write_generated(store.root, "base/index.md", render_base(store, notes), out)
    fits = write_important(store, notes, cfg_raised, out)
    topics = topic_files(store, notes)
    for rel, text in topics.items():
        write_generated(store.root, rel, text, out)
    tdir = store.root / "topics"
    for path in sorted(tdir.glob("*.md")) if tdir.is_dir() else []:  # 지금 노트에 없는 태그 (지우지 않는다)
        rel = f"topics/{path.name}"
        if rel not in topics and not path.name.startswith("."):
            write_generated(store.root, rel, f"# {path.stem}\n\n(이 태그를 쓰는 노트 없음)\n", out)
    for name, cond in VIEWS.items():
        write_generated(store.root, f"views/{name}.base", _view(name, cond), out)
    return out, fits


def rebuild_indexes(ctx: RunContext) -> StepResult:
    raised = len(read_decisions(ctx.cfg)["lines_raised"])
    out, fits = rebuild(ctx.store, raised, ctx.log)
    for rel in out.changed:
        ctx.log(f"인덱스: {rel}")
    for rel in out.refused:
        ctx.log(f"인덱스: {rel} 자리에 노트가 있어 쓰지 않음")
    if out.refused:
        ctx.report.note(f"인덱스: 노트가 있어 쓰지 않음 ({', '.join(out.refused)})")
    if not fits:
        ctx.log("인덱스: 장기기억이 상한을 넘음 (SessionStart가 잘라 넣음, 강등 질문은 사용 기록 단계가 만든다)")
    return StepResult("ok", f"인덱스: 바뀐 파일 {len(out.changed)}개" + ("" if fits else ", 장기기억 상한 넘음"),
                      {"changed": len(out.changed), "refused": len(out.refused), "important_fits": fits})
