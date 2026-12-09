"""state/curate/decisions.json: 버튼 답이 남긴 기억. 처리기(봇 lock)와 루틴(루틴 lock)이 쓰고 같은 lock이라 겹치지 않는다.

{"v": 1,
 "applied": {"<qid>": "<날>"},                 # 효과를 끝까지 적용한 버튼 답 (90일 지나면 지움)
 "keep": {"<note id>": "<날>"},                # 강등 질문 "유지": KEEP_DAYS 동안 다시 묻지 않음
 "skip": {"<note id>": {"date", "sessions"}},  # promote_full "올리지 않음": 그 뒤 근거만 승급 점수로 셈
 "counter_ack": {"<pattern id>": [관찰 id]},   # 반증 "유지": 이 반증은 다시 세지 않음
 "revise": {"<pattern id>": "<날>"},           # 반증 "고쳐 쓰기": 다음 패턴 갱신이 다시 씀
 "lines_raised": ["<qid>"]}                    # "상한 늘리기": 장기 인덱스 줄 상한 +20줄씩
모든 변경은 집합 연산이라 다시 해도 같다.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import List

from sb.config import Config
from sb.state import read_json, state_dir, write_json

APPLIED_KEEP_DAYS = 90


def decisions_path(cfg: Config) -> Path:
    return state_dir(cfg) / "curate" / "decisions.json"


def read_decisions(cfg: Config) -> dict:
    """없으면 빈 것. 깨졌으면 StateError(추측하지 않음)."""
    data = read_json(decisions_path(cfg)) or {}
    out = {"v": 1}
    for key in ("applied", "keep", "skip", "counter_ack", "revise"):
        out[key] = dict(data.get(key) or {}) if isinstance(data.get(key), dict) else {}
    out["lines_raised"] = [str(x) for x in data.get("lines_raised") or [] if isinstance(x, str)]
    return out


def write_decisions(cfg: Config, data: dict, today: str) -> None:
    cutoff = (date.fromisoformat(today) - timedelta(days=APPLIED_KEEP_DAYS)).isoformat()
    data["applied"] = {q: d for q, d in data.get("applied", {}).items() if str(d) >= cutoff}
    write_json(decisions_path(cfg), data)


def apply_changes(cfg: Config, changes: List[list], today: str) -> None:
    """루틴 계획이 남긴 decisions 변경. 지금은 고쳐 쓴 패턴의 revise 지우기뿐이다:
    ["revise_done", 패턴 id, 반영한 반증 관찰 id…] → revise에서 지우고 그 반증은 확인한 것(counter_ack)으로 둔다."""
    if not changes:
        return
    data = read_decisions(cfg)
    before = repr(data)
    for change in changes:
        if len(change) >= 2 and change[0] == "revise_done":
            pattern = str(change[1])
            data["revise"].pop(pattern, None)
            ack = list(data["counter_ack"].get(pattern) or [])
            ack += [str(o) for o in change[2:] if str(o) not in ack]
            if ack:
                data["counter_ack"][pattern] = ack
    if repr(data) != before:
        write_decisions(cfg, data, today)
