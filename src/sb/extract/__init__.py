"""2a 추출 (stub). 루틴 단계 4·5가 부른다. 진입점 이름(extract, close_sessions)은 유지한다."""
from __future__ import annotations

from sb.routine import RunContext, StepResult


def extract(ctx: RunContext) -> StepResult:
    """수집함 → 단기기억 (D68–D71, D76)."""
    return StepResult("skipped", "아직 없음")


def close_sessions(ctx: RunContext) -> StepResult:
    """완료되고 끝까지 추출된 수집함 파일을 archive/inbox/로 옮긴다 (D70)."""
    return StepResult("skipped", "아직 없음")
