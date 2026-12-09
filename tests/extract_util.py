"""2a 추출 테스트 공용 도구."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from sb.config import Config

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 9, 21, 0, tzinfo=KST)
TODAY = NOW.date().isoformat()
RUN = "20261209T210000-mac-mini-seongmin"


def make_cfg(tmp_path: Path) -> Config:
    brain = tmp_path / "brain"
    for d in ("base", "important", "projects", "archive", "inbox", "state"):
        (brain / d).mkdir(parents=True, exist_ok=True)
    (brain / "base" / "index.md").write_text("# 단기기억\n", encoding="utf-8")
    return Config("personal", "mac-mini-seongmin", brain, None)


def entry(kind: str, text: str = "", *, sid: str = "s1", ts: Optional[str] = None, minute: int = 0,
          project: Optional[str] = "second-brain", cwd: str = "/Users/u/second-brain", **fields) -> dict:
    e = {"v": 1, "ts": ts or (NOW - timedelta(hours=1) + timedelta(minutes=minute)).isoformat(timespec="seconds"),
         "session_id": sid, "device": "mac-mini-seongmin", "cwd": cwd, "kind": kind}
    if project is not None:
        e["project"] = project
    if text:
        e["text"] = text
    e.update(fields)
    return e


def write_inbox(cfg: Config, sid: str, entries: List[dict], *, tail: str = "") -> Path:
    path = cfg.brain_root / "inbox" / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for e in entries:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
        f.write(tail)
    return path


# ---- 가짜 LLM: 새 줄의 지시 글로 판단을 정한다(같은 입력 → 같은 응답) ----
#   "CREATE <type> <제목>"  → create (observation이면 그 세션 id를 sessions에: 프롬프트가 시키는 대로)
#   "OBS-NOSESS <제목>"     → sessions를 빠뜨린 관찰
#   "UPDATE <id> <본문>"    → update (body 바꿈)
#   "APPLIED <id>"          → applied 이벤트(그 줄)
#   "BAD"                   → 형식이 틀린 op

import re  # noqa: E402

from sb.llm import LlmResult  # noqa: E402

_NEW = re.compile(r"^\[(\d+)\.(\d+)\] \S+ [^:]+: (.*)$")


def respond(prompt: str) -> dict:
    ops, applied = [], []
    sids = dict(re.findall(r"^### 세션 (\d+): (\S+)$", prompt, re.M))
    new = prompt.split("#### 새 줄 (추출할 것)")[1:]
    for block in new:
        for line in block.split("\n### 세션")[0].splitlines():
            m = _NEW.match(line)
            if not m:
                continue
            ref, words = f"{m.group(1)}.{m.group(2)}", m.group(3).split(" ")
            if words[0] == "CREATE":
                meta = {"weight": 1, "sessions": [sids[m.group(1)]]} if words[1] == "observation" else {}
                ops.append({"op": "create", "type": words[1], "title": " ".join(words[2:]), "summary": "요약",
                            "body": f"근거 {ref}\n", "meta": meta,
                            "reason": f"{ref}에서", "project": " ".join(words[2:]) if words[1] == "project" else None})
            elif words[0] == "OBS-NOSESS":
                ops.append({"op": "create", "type": "observation", "title": " ".join(words[1:]), "summary": "요약",
                            "body": "", "meta": {"weight": 1}, "reason": f"{ref}에서", "project": None})
            elif words[0] == "UPDATE":
                ops.append({"op": "update", "id": words[1], "meta": {"tags": ["고침"]},
                            "body": " ".join(words[2:]) + "\n", "reason": f"{ref}에서 고침"})
            elif words[0] == "APPLIED":
                applied.append({"note_id": words[1], "ref": ref})
            elif words[0] == "BAD":
                ops.append({"op": "delete", "id": "x"})
    if "### 새로 제외된 것" in prompt:
        for line in prompt.split("### 새로 제외된 것")[1].splitlines():
            if line.startswith("- ["):
                title = line.split("] ", 1)[1].split(" (")[0]
                ops.append({"op": "create", "type": "observation", "title": f"제외 관찰 {title}", "summary": "s",
                            "body": "", "meta": {"weight": 1}, "reason": "제외에서",
                            "project": None})
    return {"ops": ops, "applied": applied}


class FakeLlm:
    def __init__(self, fn=respond, fail_at=None):
        self.fn = fn
        self.prompts = []
        self.fail_at = fail_at  # 이 번째(1부터) 호출에서 LlmError

    def __call__(self, prompt, schema, **kw):
        from sb.llm import LlmError
        self.prompts.append(prompt)
        if self.fail_at is not None and len(self.prompts) == self.fail_at:
            raise LlmError("가짜 시간 초과")
        return LlmResult(self.fn(prompt))


def make_ctx(cfg, llm=None, run_id: str = RUN, now=None):
    from sb.notes import NoteStore
    from sb.report import Report
    from sb.routine import RunContext
    now = now or NOW
    store = NoteStore(cfg.brain_root, run_id, now)
    store.scan()
    logs: list = []
    ctx = RunContext(cfg, now, now.date().isoformat(), run_id, store, Report(cfg, now.date().isoformat(),
                     cfg.device, run_id), None, None, llm or FakeLlm(), logs.append)
    ctx.logs = logs  # type: ignore[attr-defined]
    return ctx
