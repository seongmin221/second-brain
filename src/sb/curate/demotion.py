"""장기 노트를 "내릴까요?"라고 물어도 되는가 — 강등 질문(7단계)과 자리 부족 질문(9단계)이 함께 쓰는 판정 하나 (리뷰 2).

내릴 후보가 아닌 노트:
- 보호된 노트(facts.protected)
- 이 계획이 이미 정한 노트(Plan.free: 방금 옮기거나 다른 질문에 쓴 것)
- 사용자의 "유지" 결정이 KEEP_DAYS 안인 노트
- 열려 있는 정리 질문에 이미 나온 노트(demote의 note_id, promote_full의 x·y)

지키는 불변식: 열린 질문 전체에서 노트 하나는 많아야 한 번 내릴 후보로 나온다. 그래서 자리 부족 질문에 모두 "바꾸기"로
답해도 X 하나마다 서로 다른 Y 하나가 내려가 장기기억 수가 늘지 않는다.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional, Set

from sb.curate.facts import protected
from sb.curate.journal import Plan
from sb.messenger import open_questions
from sb.notes import Note
from sb.routine import RunContext

KEEP_DAYS = 90
QUESTION_KEYS = {"demote": ("note_id",), "promote_full": ("x", "y")}


class DownGate:
    def __init__(self, ctx: RunContext, plan: Plan, decisions: dict):
        self.plan = plan
        keep_after = (ctx.now.date() - timedelta(days=KEEP_DAYS)).isoformat()
        self.kept: Set[str] = {nid for nid, d in decisions["keep"].items() if str(d) >= keep_after}
        self.asked: Set[str] = set()       # 열린 질문에 나온 노트
        self.going_down: Set[str] = set()  # 그중 강등 질문(답하면 내려가 자리가 빔)
        self.full_x: Set[str] = set()      # 열린 자리 부족 질문의 X
        for q in open_questions(ctx.cfg, ctx.log):
            for key in QUESTION_KEYS.get(q.kind, ()):
                if q.payload.get(key):
                    self.asked.add(str(q.payload[key]))
            if q.kind == "demote" and q.payload.get("note_id"):
                self.going_down.add(str(q.payload["note_id"]))
            if q.kind == "promote_full" and q.payload.get("x"):
                self.full_x.add(str(q.payload["x"]))

    def why_not(self, note: Note) -> Optional[str]:
        """내릴 후보가 될 수 없는 이유. 될 수 있으면 None."""
        if protected(note):
            return protected(note)
        if not self.plan.free(note.id):
            return "이번 정리에서 이미 정함"
        if note.id in self.kept:
            return f"유지 결정 {KEEP_DAYS}일 안"
        if note.id in self.asked:
            return "열린 질문에 이미 나옴"
        return None

    def ok(self, note: Note) -> bool:
        return self.why_not(note) is None
