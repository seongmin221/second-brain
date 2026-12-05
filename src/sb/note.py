"""sb-note: 작업 중인 Claude가 결정 순간에 남기는 한 줄 메모 (D41, D63, D68, D70).
hook이 명령을 파싱하지 않고, CLAUDE_CODE_SESSION_ID로 세션을 찾아 수집함에 직접 쓴다."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Mapping, Optional, Tuple

from sb.config import ConfigError, brain_available, load_config, valid_session_id
from sb.hooks import collection_disabled
from sb.inbox import append_entry, make_entry
from sb.textclean import clean_text

NOTE_KINDS = ("decision", "rejection", "reversal", "scope", "mark", "end")

USAGE = (
    "사용법: sb-note <kind> \"<한 줄>\" [--note <노트 id>]\n"
    "  kind: decision | rejection | reversal | scope | mark | end\n"
    "  mark는 --note <노트 id>가 필요하다\n"
)


class UsageError(Exception):
    pass


@dataclass(frozen=True)
class NoteCmd:
    kind: str
    text: str
    note_id: Optional[str]


def parse_args(argv: List[str]) -> NoteCmd:
    args = list(argv)
    note_id: Optional[str] = None
    if "--note" in args:
        i = args.index("--note")
        if i + 1 >= len(args) or not args[i + 1].strip():
            raise UsageError("--note 뒤에 노트 id가 필요함")
        note_id = args[i + 1]
        del args[i:i + 2]
    if len(args) != 2:
        raise UsageError("kind와 한 줄 내용이 필요함")
    kind, text = args
    if kind not in NOTE_KINDS:
        raise UsageError(f"모르는 kind: {kind}")
    if not text.strip():
        raise UsageError("내용이 비어 있음")
    if "\n" in text or "\r" in text:
        raise UsageError("내용은 한 줄이어야 함")
    if kind == "mark" and note_id is None:
        raise UsageError("mark는 --note <노트 id>가 필요함")
    if kind != "mark" and note_id is not None:
        raise UsageError("--note는 mark에만 쓴다")
    return NoteCmd(kind, text, note_id)


def run_note(argv: List[str], env: Mapping[str, str], cwd: str, now: datetime,
             config_path: Path) -> Tuple[int, str, str]:
    try:
        cmd = parse_args(argv)
    except UsageError as e:
        return 2, "", f"sb-note: {e}\n{USAGE}"
    if collection_disabled(env, cwd):
        return 0, "sb-note: 건너뜀 (수집 꺼짐)\n", ""
    session_id = env.get("CLAUDE_CODE_SESSION_ID", "")
    if not valid_session_id(session_id):
        return 1, "", "sb-note: 세션 id(CLAUDE_CODE_SESSION_ID)가 없어 기록하지 않음\n"
    try:
        cfg = load_config(config_path)
    except ConfigError as e:
        if not Path(config_path).exists():
            return 1, "", "sb-note: 설정 파일이 없어 기록하지 않음\n"
        return 1, "", f"sb-note: 설정 파일이 잘못되어 기록하지 않음 ({e})\n"
    if not brain_available(cfg):
        return 0, f"sb-note: 건너뜀 (저장소 없음: {cfg.brain_root})\n", ""
    fields = {"note_kind": cmd.kind, "text": clean_text(cmd.text)}
    if cmd.note_id is not None:
        fields["note_id"] = cmd.note_id
    try:
        written = append_entry(cfg, make_entry(cfg, "note", session_id, cwd, now, **fields))
    except OSError as e:
        return 1, "", f"sb-note: 기록 실패 ({type(e).__name__}: {e})\n"
    if written is None:  # 쓰는 사이 저장소가 사라짐
        return 0, f"sb-note: 건너뜀 (저장소 없음: {cfg.brain_root})\n", ""
    return 0, "sb-note: 기록됨\n", ""
