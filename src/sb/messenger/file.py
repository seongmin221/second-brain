"""가짜 메신저: 보낼 것을 <dir>/messages.jsonl에 한 줄씩 덧붙인다 (2b 개발과 Slack 전 운영용)."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from sb.fsio import append_jsonl
from sb.messenger import MessengerError, Question, _now_iso, question_to_dict


class FileMessenger:
    def __init__(self, dir: Path):
        self.dir = Path(dir)
        self.path = self.dir / "messages.jsonl"

    def _append(self, obj: dict) -> str:
        try:
            try:
                with open(self.path, encoding="utf-8") as f:  # 닫는다 (리뷰 4-8)
                    count = sum(1 for _ in f)
            except FileNotFoundError:
                count = 0
            append_jsonl(self.path, {"ts": _now_iso(), **obj})
        except OSError as e:
            raise MessengerError(f"{self.path}에 쓰지 못함: {e}") from e
        return f"file-{count + 1}"

    def send_text(self, text: str, thread: Optional[str] = None) -> str:
        return self._append({"op": "text", "thread": thread, "text": text})

    def send_file(self, path: Path, comment: str = "", thread: Optional[str] = None) -> str:
        return self._append({"op": "file", "thread": thread, "path": str(path), "comment": comment})

    def ask(self, q: Question, thread: Optional[str] = None) -> str:
        return self._append({"op": "ask", "thread": thread, "question": question_to_dict(q)})
