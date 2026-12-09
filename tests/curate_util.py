"""2c 정리 테스트 공용 도구. 노트는 테스트가 파일로 바로 만든다(created·modified 날짜를 정하려고)."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, List, Optional

from sb.config import Config
from sb.frontmatter import dump
from sb.llm import LlmError, LlmResult

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 9, 21, 0, tzinfo=KST)
TODAY = NOW.date().isoformat()
RUN = "20261209T210000-mac-mini-seongmin"


def make_cfg(tmp_path: Path) -> Config:
    brain = tmp_path / "brain"
    for d in ("base", "important", "projects", "archive", "inbox", "state", "usage"):
        (brain / d).mkdir(parents=True, exist_ok=True)
    return Config("personal", "mac-mini-seongmin", brain, None)


def ago(days: int) -> str:
    return (NOW.date() - timedelta(days=days)).isoformat()


def ts_ago(days: float) -> str:
    return (NOW - timedelta(days=days)).isoformat(timespec="seconds")


_SEQ = {"n": 0}


def put(cfg: Config, folder: str, title: str, type_: str, *, note_id: Optional[str] = None, age: int = 0,
        modified_age: Optional[int] = None, body: str = "", summary: Optional[str] = None, **meta) -> str:
    """노트 파일 하나. age일 전에 만들고 modified_age일 전에 고친 것으로 적는다. id를 돌려준다."""
    if note_id is None:
        _SEQ["n"] += 1
        note_id = f"20261101-{_SEQ['n']:04d}"
    tier = meta.pop("tier", "important" if folder == "important" else "base")
    fm = {"id": note_id, "type": type_, "tier": tier, "summary": summary or f"{title} 요약",
          "created": ago(age), "modified": ago(age if modified_age is None else modified_age)}
    fm.update({k: v for k, v in meta.items() if v is not None})
    path = cfg.brain_root / folder / f"{title}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump(fm, body), encoding="utf-8")
    return note_id


def obs(cfg: Config, title: str, *, sessions: Optional[List[str]] = None, weight: int = 2, age: int = 1,
        explicit: bool = False, kind: str = "작업 방식", note_id: Optional[str] = None, **meta) -> str:
    return put(cfg, "base", title, "observation", note_id=note_id, age=age, weight=weight, explicit=explicit,
               kind=kind, sessions=sessions, **meta)


def session(cfg: Config, sid: str, archived: bool = False) -> None:
    folder = cfg.brain_root / ("archive/inbox" if archived else "inbox")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{sid}.jsonl").write_text(json.dumps({"v": 1, "session_id": sid, "kind": "user", "text": "x"}) + "\n")


def use(cfg: Config, note_id: str, event: str, days_ago: float, device: str = "mac-mini-seongmin") -> None:
    path = cfg.brain_root / "usage" / f"personal-{device}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": ts_ago(days_ago), "id": note_id, "event": event}) + "\n")


class FakeLlm:
    """정해진 함수로 응답한다. 받은 프롬프트를 모은다. fail_at번째 호출에서 LlmError."""

    def __init__(self, fn: Callable[[str, dict], dict], fail_at: Optional[int] = None):
        self.fn = fn
        self.fail_at = fail_at
        self.prompts: List[str] = []

    def __call__(self, prompt, schema, **kw):
        self.prompts.append(prompt)
        if self.fail_at is not None and len(self.prompts) == self.fail_at:
            raise LlmError("가짜 시간 초과")
        return LlmResult(self.fn(prompt, schema))


def make_ctx(cfg: Config, llm=None, run_id: str = RUN, now: Optional[datetime] = None):
    from sb.notes import NoteStore
    from sb.report import Report
    from sb.routine import RunContext
    now = now or NOW
    store = NoteStore(cfg.brain_root, run_id, now)
    store.scan()
    logs: list = []
    ctx = RunContext(cfg, now, now.date().isoformat(), run_id, store,
                     Report(cfg, now.date().isoformat(), cfg.device, run_id), None, None,
                     llm or FakeLlm(lambda p, s: {}), logs.append)
    ctx.logs = logs  # type: ignore[attr-defined]
    return ctx


def exclude_line(cfg: Config, note_id: str, stage: str, action: str, at: str, n: int = 1, date_: str = "") -> None:
    """2b excluded.jsonl 한 줄(op exclude)."""
    path = cfg.brain_root / "state" / "excluded.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"v": 1, "op": "exclude", "date": date_ or at[:10], "n": n, "stage": stage, "action": action,
           "note_id": note_id, "title": "t", "type": "lesson", "reason": "틀림", "undo_version": None,
           "reply_ts": "1.1", "device": "d", "at": at}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
