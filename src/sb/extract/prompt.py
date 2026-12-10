"""추출 묶음, 프롬프트 글, 응답 스키마와 검사 (D34, D42, D68–D71, D76, D79).

묶음(Chunk)은 LLM 호출 한 번의 단위다. 여러 세션의 새 줄 구간(Segment)을, 렌더한 프롬프트 전체가
PROMPT_CHARS를 넘지 않을 만큼 담는다(리뷰 1-3). 새로 제외된 항목은 세션 줄과 섞지 않고 따로 묶는다(리뷰 1-1).
응답 검사(prepare)는 op를 parse_op로 거르고, 같은 노트의 update를 하나로 접고, applied·marked 이벤트를 만든다.
이벤트의 ts는 근거 줄의 ts다: 다시 적용해도 같은 usage 줄이 된다 (2a 결정 3).
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from sb.config import Config
from sb.exclude import active_exclusions
from sb.extract.sessions import Line, Session, archived_paths
from sb.frontmatter import FrontmatterError
from sb.notes import ALLOWED_FIELDS, OP_SCHEMA, SCRIPT_FIELDS, NoteStore, OpError, UpdateOp, parse_op
from sb.project import project_name

# 프롬프트 전체(지시문·제외 예시·맥락·새 줄)의 상한. 아래 조각 상한의 최악 합이 이 안에 들어오므로
# 어떤 세션도 혼자 상한을 넘지 않는다(그 세션 때문에 추출이 매일 실패하지 않게). tests가 최악 합을 확인한다
PROMPT_CHARS = 80_000
CONTEXT_CHARS = 15_000  # 구간 하나의 맥락(이미 추출한 앞 줄)
LINE_CHARS = 20_000  # 줄 하나. 넘는 뒷부분은 생략하고 파일을 Read로 보게 한다
EXCLUSION_CHARS = 500  # 제외 항목 하나
ARCHIVED_SHOWN = 5  # 같은 세션의 끝난 앞부분 파일 목록
EXCLUDED_EXAMPLES = 20
TEMPLATE = Path(__file__).resolve().parent.parent / "prompts" / "extract.md"

RESPONSE_SCHEMA: dict = {
    "type": "object", "additionalProperties": False, "required": ["ops", "applied"],
    "properties": {
        "ops": {"type": "array", "items": OP_SCHEMA},
        "applied": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["note_id", "ref"],
            "properties": {"note_id": {"type": "string"},
                           "ref": {"type": "string", "description": "근거 줄 번호, 예: 2.15"}}}},
    },
}


class BadResponse(Exception):
    """응답 모양이 스키마와 다름(--json-schema가 지키므로 드묾). 단계를 실패로 만든다."""


@dataclass
class Segment:
    no: int  # 묶음 안 세션 번호(1부터)
    session: Session
    start: int  # 이 구간의 첫 줄(포함)
    end: int  # 끝 줄(제외)

    @property
    def sid(self) -> str:
        return self.session.sid

    def new_lines(self) -> List[Line]:
        return self.session.lines[self.start:self.end]


@dataclass
class Chunk:
    segments: List[Segment]
    new_exclusions: List[dict] = field(default_factory=list)  # 관찰로 판단할 새 제외 항목 (Task 10)

    def sids(self) -> List[str]:
        return [s.sid for s in self.segments]

    def line(self, ref: str) -> Optional[Tuple[Segment, Line]]:
        """"2.15" → (구간, 줄). 묶음의 새 줄이 아니면 None."""
        try:
            no, n = (int(x) for x in str(ref).strip().split("."))
        except ValueError:
            return None
        for seg in self.segments:
            if seg.no == no and seg.start <= n < seg.end:
                return seg, seg.session.lines[n]
        return None


# ---- 줄 글 ----

_KIND = {"user": "사용자", "assistant": "Claude"}


def render_entry(e: Optional[dict]) -> str:
    if e is None:
        return "(읽지 못한 줄)"
    kind = e.get("kind")
    ts = e.get("ts", "")
    if kind in _KIND:
        head = _KIND[kind]
    elif kind == "agent":
        head = f"다른 에이전트({e.get('from', '?')}), 사용자 글 아님"
    elif kind == "note":
        head = f"메모({e.get('note_kind')}" + (f", 노트 {e.get('note_id')}" if e.get("note_id") else "") + ")"
    elif kind == "qa":
        qa = []
        for item in e.get("items") or []:
            if isinstance(item, dict):
                qa.append(f"질문 {item.get('question')!s} / 선택지 {item.get('options')} → 답 {item.get('answer')}")
        return f"{ts} 질문 답변: " + " | ".join(qa)
    else:
        head = str(kind)
    return f"{ts} {head}: {e.get('text', '')}"


def _clip(text: str, limit: int, hint: str) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f" …(뒤 {len(text) - limit}자 생략{hint})"


def _line_text(seg_no: int, line: Line) -> str:
    return f"[{seg_no}.{line.n}] " + _clip(render_entry(line.entry), LINE_CHARS, ". 위 파일에서 Read로 볼 수 있음")


# ---- 묶음 ----

_NO_SESSIONS = "(새 줄 없음)"


def make_chunks(sessions: List[Tuple[Session, int]], cfg: Config, today: str = "", examples: List[dict] = (),
                new_exclusions: List[dict] = (), limit: Optional[int] = None) -> List[Chunk]:
    """(세션, 시작 줄) 목록 → 묶음. 묶음마다 build_prompt 글자 수가 limit 이하다(리뷰 1-3).

    크기는 실제로 보낼 글로 잰다: 고정 부분(지시문·제외 예시) + 구간마다 머리·맥락 + 새 줄. 한 세션이 크면 줄
    단위로 나눈다. 새 줄이 없는 세션은 뺀다. 새로 제외된 항목은 세션이 없는 묶음으로 앞에 둔다.
    """
    limit = PROMPT_CHARS if limit is None else limit
    fixed = len(build_prompt(Chunk([]), cfg, today, examples)) - len(_NO_SESSIONS)
    chunks: List[Chunk] = []
    ex: List[dict] = []
    for x in new_exclusions:
        if ex and len(build_prompt(Chunk([], ex + [x]), cfg, today, examples)) > limit:
            chunks.append(Chunk([], ex))
            ex = []
        ex.append(x)
    if ex:
        chunks.append(Chunk([], ex))
    current: List[Segment] = []
    used = fixed
    for s, start in sessions:
        i = start
        while i < len(s.lines):
            no = len(current) + 1
            sep = 2 if current else 0  # 구간 사이 "\n\n"
            head = len(_render_segment(Segment(no, s, i, i), cfg.brain_root))  # 머리·맥락·"새 줄" 제목
            j, size = i, sep + head
            while j < len(s.lines):
                add = 1 + len(_line_text(no, s.lines[j]))
                if used + size + add > limit and not (j == i and not current):
                    break
                size += add  # 빈 묶음의 첫 줄은 넘어도 넣는다(조각 상한 때문에 실제로는 넘지 않음)
                j += 1
            if j == i:  # 지금 묶음에 자리가 없음 → 새 묶음
                chunks.append(Chunk(current))
                current, used = [], fixed
                continue
            current.append(Segment(no, s, i, j))
            used += size
            i = j
    if current:
        chunks.append(Chunk(current))
    return chunks


# ---- 프롬프트 ----

def segment_project(seg: Segment) -> Optional[str]:
    """수집함 항목의 project(그 기기에서 계산, 결정 2). 없으면(옛 항목) 이 기기에서 cwd로 계산한다."""
    lines = seg.session.lines
    found = Counter(l.entry["project"] for l in lines if l.entry and isinstance(l.entry.get("project"), str))
    if found:
        return found.most_common(1)[0][0]
    cwds = Counter(l.entry["cwd"] for l in lines if l.entry and isinstance(l.entry.get("cwd"), str) and l.entry["cwd"])
    if not cwds:
        return None
    try:
        return project_name(Path(cwds.most_common(1)[0][0]))
    except (OSError, ValueError):
        return None


def _context(seg: Segment) -> List[str]:
    out: List[str] = []
    used = 0
    for line in reversed(seg.session.lines[:seg.start]):
        text = _line_text(seg.no, line)
        if used + len(text) > CONTEXT_CHARS:
            out.append("(더 앞부분은 생략. 위 파일을 Read로 볼 수 있음)")
            break
        out.append(text)
        used += len(text)
    return list(reversed(out))


def _render_segment(seg: Segment, brain_root: Path) -> str:
    s = seg.session
    device = next((l.entry.get("device") for l in s.lines if l.entry), None)
    out = [f"### 세션 {seg.no}: {s.sid}", f"- 기기: {device}", f"- 프로젝트: {segment_project(seg) or '(알 수 없음)'}",
           f"- 파일: {s.path}"]
    archived = archived_paths(brain_root, s.sid)
    if archived:
        shown = archived[-ARCHIVED_SHOWN:]
        more = f" 외 {len(archived) - len(shown)}개는 같은 폴더" if len(archived) > len(shown) else ""
        out.append("- 같은 세션의 끝난 앞부분(Read로 볼 수 있음): " + ", ".join(str(p) for p in shown) + more)
    context = _context(seg)
    if context:
        out += ["", "#### 맥락 (이미 추출함)"] + context
    out += ["", "#### 새 줄 (추출할 것)"] + [_line_text(seg.no, l) for l in seg.new_lines()]
    return "\n".join(out)


def exclusions(cfg: Config) -> List[dict]:
    """사용자가 보고에서 뺀 항목(2b의 sb.exclude.active_exclusions).
    state/excluded.jsonl을 직접 해석하지 않는다 (2b 계약)."""
    return list(active_exclusions(cfg))


def _render_exclusion(x: dict) -> str:
    return "- " + _clip(f"[{x.get('stage')}/{x.get('action')}] {x.get('title')} ({x.get('type')}): "
                        f"{x.get('reason') or '이유 없음'}", EXCLUSION_CHARS, "")


def _render_fields() -> str:
    """type별 허용 필드 표. 검증 기준(ALLOWED_FIELDS)에서 만들어 프롬프트와 검증이 어긋나지 않게 한다."""
    rows = ["| type | 쓸 수 있는 필드 |", "| --- | --- |"]
    for type_, fields in ALLOWED_FIELDS.items():
        names = [f"`{f}`(최상위)" if f == "project" else f"`{f}`" for f in fields if f not in ("type", "summary")]
        rows.append(f"| `{type_}` | {' · '.join(names)} |")
    return "\n".join(rows)


def build_prompt(chunk: Chunk, cfg: Config, today: str, examples: List[dict]) -> str:
    shown = examples[-EXCLUDED_EXAMPLES:]
    ex_text = "\n".join(_render_exclusion(x) for x in shown) if shown else "(없음)"
    new_ex = ""
    if chunk.new_exclusions:
        new_ex = ("\n### 새로 제외된 것 (관찰로 남길지 판단)\n\n"
                  "사용자가 보고에서 아래 항목을 뺐다. 이유가 사용자의 선택·성향을 드러내면 observation으로 만들거나 "
                  "기존 관찰을 고친다. 단순 오탐·중복이면 만들지 않는다.\n\n"
                  + "\n".join(_render_exclusion(x) for x in chunk.new_exclusions) + "\n")
    sessions = "\n\n".join(_render_segment(seg, cfg.brain_root) for seg in chunk.segments) or _NO_SESSIONS
    text = TEMPLATE.read_text(encoding="utf-8")
    for key, value in (("today", today), ("brain", str(cfg.brain_root)), ("exclusions", ex_text),
                       ("new_exclusions", new_ex), ("fields", _render_fields()),
                       ("sessions", sessions)):
        text = text.replace("{{" + key + "}}", value)
    return text


# ---- 응답 검사 ----

@dataclass
class Prepared:
    ops: List[dict]  # parse_op를 지난 op (update는 노트마다 하나로 접음)
    events: List[dict]  # usage 줄 {"ts", "id", "event"}
    errors: List[str]  # 거부한 op·이벤트
    warnings: List[str] = field(default_factory=list)  # 적용했지만 알릴 것


def _union(old: object, new: object) -> list:
    """앞 목록 뒤에 새 항목을 순서대로 붙인다(중복 없음)."""
    out = list(old) if isinstance(old, list) else []
    for x in new if isinstance(new, list) else []:
        if x not in out:
            out.append(x)
    return out


def _fold(first: dict, later: dict) -> dict:
    meta = dict(first.get("meta") or {})
    later_meta = dict(later.get("meta") or {})
    if isinstance(meta.get("sessions"), list) and isinstance(later_meta.get("sessions"), list):
        later_meta["sessions"] = _union(meta["sessions"], later_meta["sessions"])
    meta.update(later_meta)
    body = later.get("body") if later.get("body") is not None else first.get("body")
    reasons = [r for r in (first.get("reason"), later.get("reason")) if r]
    return {**first, "meta": meta, "body": body, "reason": " / ".join(reasons)}


_SESSION_TYPES = {"observation": "관찰", "correction": "교정"}  # 근거 세션(sessions)을 적는 type


def _drop_foreign_fields(obj: object, store: NoteStore) -> Tuple[object, str, List[str]]:
    """그 type에 없는 meta 필드를 뺀 op와 type, 뺀 키를 돌려준다. LLM이 다른 type의 필드(관찰의 sessions를 fact에,
    일반 노트의 keywords를 관찰에)를 덧붙였다고 노트 전체를 버리면 내용을 잃는다(2026-12-10 첫 루틴 거부 7건).
    스크립트 전용 필드·type·summary는 빼지 않는다: 잘못 쓴 것이라 parse_op·적용이 그대로 거부한다.
    update의 type은 노트의 지금 type이다. 노트를 못 읽으면 건드리지 않는다(적용할 때 같은 이유로 거부된다)."""
    if not isinstance(obj, dict) or not isinstance(obj.get("meta"), dict):
        return obj, "", []
    type_ = obj.get("type")
    if obj.get("op") == "update":
        try:
            type_ = store.get(str(obj.get("id"))).meta.get("type")
        except (KeyError, OpError, FrontmatterError, OSError, UnicodeDecodeError):
            return obj, "", []
    allowed = ALLOWED_FIELDS.get(str(type_))
    if allowed is None:
        return obj, "", []
    keep = ("type", "summary") + SCRIPT_FIELDS
    dropped = [k for k, v in obj["meta"].items() if k not in allowed and k not in keep and v is not None]
    if not dropped:
        return obj, str(type_), []
    meta = {k: v for k, v in obj["meta"].items() if k not in dropped}
    return {**obj, "meta": meta}, str(type_), dropped


def prepare(data: object, chunk: Chunk, store: NoteStore) -> Prepared:
    if not isinstance(data, dict) or not isinstance(data.get("ops"), list) \
            or not isinstance(data.get("applied", []), list):
        raise BadResponse(f"추출 응답 모양이 틀림: {type(data).__name__}")
    errors: List[str] = []  # 거부: 그 op·이벤트를 적용하지 않음
    warnings: List[str] = []  # 적용은 하지만 알릴 것 (리뷰 1-4: 거부로 세지 않는다)
    ops: List[dict] = []
    update_at: Dict[str, int] = {}
    for i, obj in enumerate(data["ops"], 1):
        obj, type_, dropped = _drop_foreign_fields(obj, store)
        if dropped:
            warnings.append(f"op {i}: {type_} 노트에 쓸 수 없는 필드라 뺌: {', '.join(dropped)}")
        try:
            op = parse_op(obj)
        except OpError as e:
            errors.append(f"op {i}: {e}")
            continue
        raw = dict(obj)  # type: ignore[arg-type]
        if isinstance(op, UpdateOp):
            if op.id in update_at:  # 한 판단에서 같은 노트를 두 번 고침 → 하나로 (다시 적용 규칙의 before가 하나이게)
                k = update_at[op.id]
                ops[k] = _fold(ops[k], raw)
                continue
            update_at[op.id] = len(ops)
        elif op.type in _SESSION_TYPES and not (op.meta or {}).get("sessions"):
            # 근거 세션은 LLM이 밝힌다. 스크립트는 추측해 채우지 않는다: 묶음에는 제외 검토처럼 세션 줄이 아닌
            # 근거도 들어가므로, 묶음의 세션을 붙이면 관계없는 세션이 패턴·승급 근거로 세어진다 (리뷰 1-1)
            warnings.append(f"op {i}: {_SESSION_TYPES[op.type]}에 sessions가 없음")
        ops.append(raw)
    for raw in ops:  # update의 sessions는 노트의 지금 값에 더한다: 새 세션만 주어도 옛 근거를 잃지 않는다 (2c 결정 4)
        meta = raw.get("meta")
        if raw.get("op") == "update" and isinstance(meta, dict) and isinstance(meta.get("sessions"), list):
            try:
                current = store.get(str(raw.get("id"))).meta.get("sessions")
            except (KeyError, OpError, FrontmatterError, OSError, UnicodeDecodeError):
                continue  # 적용할 때 같은 이유로 OpError가 난다
            raw["meta"] = {**meta, "sessions": _union(current, meta["sessions"])}
    events: List[dict] = []

    def add(ts: object, note_id: str, event: str) -> None:
        ev = {"ts": ts, "id": note_id, "event": event}
        if ev not in events:
            events.append(ev)

    for j, a in enumerate(data.get("applied", []), 1):
        if not isinstance(a, dict):
            errors.append(f"applied {j}: 객체가 아님")
            continue
        found = chunk.line(str(a.get("ref")))
        note_id = str(a.get("note_id"))
        if found is None or found[1].entry is None:
            errors.append(f"applied {j}: 묶음의 새 줄이 아님 ({a.get('ref')})")
        elif note_id not in store.ids:
            errors.append(f"applied {j}: 없는 노트 id ({note_id})")
        else:
            add(found[1].entry.get("ts"), note_id, "applied")
    for seg in chunk.segments:  # marked는 스크립트가 sb-note mark 줄에서 바로 만든다 (D79)
        for line in seg.new_lines():
            e = line.entry
            if e and e.get("kind") == "note" and e.get("note_kind") == "mark" and e.get("note_id"):
                if str(e["note_id"]) in store.ids:
                    add(e.get("ts"), str(e["note_id"]), "marked")
                else:
                    errors.append(f"mark [{seg.no}.{line.n}]: 없는 노트 id ({e['note_id']})")
    return Prepared(ops, events, errors, warnings)
