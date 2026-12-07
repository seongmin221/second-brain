"""2b Slack 봇 (stub). 진입점 이름(main, catch_up)은 유지한다."""
from __future__ import annotations

import sys
from typing import List

from sb.routine import RunContext, StepResult


def catch_up(ctx: RunContext) -> StepResult:
    """루틴 단계 3: 보고 스레드를 다시 읽어 ✅ 없는 답장만 처리한다 (D31, D86)."""
    return StepResult("skipped", "아직 없음")


def main(args: List[str]) -> int:
    """launchd KeepAlive 상주 프로그램 (sb bot run)."""
    sys.stderr.write("sb bot: 아직 없음 (2b에서 만든다)\n")
    return 1
