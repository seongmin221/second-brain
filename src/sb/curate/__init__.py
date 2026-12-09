"""2c 정리: 루틴 단계 6–10과 버튼 답 처리기의 진입점. STEPS·ANSWER_HANDLERS가 가리키는 이름은 유지한다.

본체는 하위 모듈에 있다. 하위 모듈 이름을 진입점 이름(promote·lint 등)과 다르게 둔다: 같으면 하위 모듈을 import할 때
이 패키지의 같은 이름 함수가 모듈로 덮인다."""
from __future__ import annotations

from datetime import datetime

from sb.config import Config
from sb.messenger import Question
from sb.routine import RunContext, StepResult


def update_patterns(ctx: RunContext) -> StepResult:
    """관찰 → 패턴 (D19, D60)."""
    from sb.curate.patterns import update_patterns as run
    return run(ctx)


def usage_and_archive(ctx: RunContext) -> StepResult:
    """사용 기록 집계, 단기기억 보관(D73), 강등 후보(D40)."""
    from sb.curate.archive import usage_and_archive as run
    return run(ctx)


def promote(ctx: RunContext) -> StepResult:
    """장기 승급 (D74, D81)."""
    from sb.curate.promotion import promote as run
    return run(ctx)


def rebuild_indexes(ctx: RunContext) -> StepResult:
    """인덱스와 뷰 재생성 (D23, D24, D34)."""
    from sb.curate.indexes import rebuild_indexes as run
    return run(ctx)


def lint(ctx: RunContext) -> StepResult:
    """주 1회 lint (D34, D80). 7일 주기는 루틴이 본다."""
    from sb.curate.linting import lint as run
    return run(ctx)


def on_demote_answer(cfg: Config, q: Question, value: str, now: datetime) -> str:
    from sb.curate.answers import handle
    return handle(cfg, q, value, now)


def on_counter_evidence_answer(cfg: Config, q: Question, value: str, now: datetime) -> str:
    from sb.curate.answers import handle
    return handle(cfg, q, value, now)


def on_promote_full_answer(cfg: Config, q: Question, value: str, now: datetime) -> str:
    from sb.curate.answers import handle
    return handle(cfg, q, value, now)
