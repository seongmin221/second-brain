"""루틴 10단계: 주 1회 lint (D34, D80). 7일 주기는 루틴이 본다(state/last-lint.json).

규칙 점검(스크립트): 깨진 wikilink, 고아 노트, 겹치는 파일 이름, 폴더와 tier가 다른 노트, archived_reason 없는 보관 노트,
합친 중복 누적 건수 → 깨진 링크는 LLM 후보로, 나머지는 보고에만.
LLM: 중복·모순 후보 쌍(지난 lint 뒤 생기거나 고친 노트 × 비슷한 노트, 충돌 사본 의심), 태그 목록, 깨진 링크.
모듈 이름이 linting인 것은 sb.curate.lint 진입점 함수가 하위 모듈로 덮이지 않게 하려는 것이다.
"""
from __future__ import annotations

import difflib
import re
from datetime import date
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Set

from sb.conflicts import SUSPECT, original_name
from sb.curate.facts import (exclusion_index, exclusion_times, folder, id_list, load_notes, note_type, protected,
                             to_date)
from sb.curate.indexes import group_label
from sb.curate.journal import Plan, begin, save_and_commit
from sb.notes import Note, OpError, parse_op
from sb.routine import RunContext, StepResult
from sb.state import read_json, state_dir

LINT_PAIRS = 40
LINT_TAG_NOTES = 50
PROMPT_CHARS = 80_000
SHOW = 5  # 보고에 이름을 보여 줄 개수
TEMPLATE = Path(__file__).resolve().parent.parent / "prompts" / "curate_lint.md"
_LINK = re.compile(r"\[\[([^\]\|#]+)(#[^\]\|]*)?(\|[^\]]*)?\]\]")
_WORD = re.compile(r"[\w가-힣]{2,}")
SKIP_TYPES = ("observation", "project")

STR = {"type": "string"}
IDS = {"type": "array", "items": STR}
_ITEM = lambda props: {"type": "array", "items": {"type": "object", "additionalProperties": False,  # noqa: E731
                                                  "required": list(props), "properties": props}}
RESPONSE_SCHEMA = {"type": "object", "additionalProperties": False,
                   "required": ["merges", "contradictions", "tag_merges", "link_fixes"], "properties": {
                       "merges": _ITEM({"keep": STR, "drop": STR, "summary": STR, "body": STR, "reason": STR}),
                       "contradictions": _ITEM({"archive": STR, "keep": STR, "reason": STR}),
                       "tag_merges": _ITEM({"from": IDS, "to": STR, "reason": STR}),
                       "link_fixes": _ITEM({"note": STR, "from": STR, "to": STR, "reason": STR})}}


class BadResponse(ValueError):
    pass


def _one(text: object) -> str:
    return " ".join(str(text or "").split())


def link_targets(body: str) -> List[str]:
    """본문의 [[이름]]·[[이름#절]]·[[이름|별칭]]·[[폴더/이름]]에서 이름."""
    return [m.group(1).strip().split("/")[-1] for m in _LINK.finditer(body or "")]


def _tags(note: Note) -> List[str]:
    tags = note.meta.get("tags")
    return [str(t).strip().lstrip("#") for t in (tags if isinstance(tags, list) else [tags] if tags else [])
            if str(t).strip().lstrip("#")]


def _tokens(note: Note) -> Set[str]:
    words = {w.lower() for w in _WORD.findall(note.path.stem)}
    words |= {t.lower() for t in _tags(note)} | {k.lower() for k in id_list(note.meta.get("keywords"))}
    return words


class _View:
    def __init__(self, ctx: RunContext):
        self.ctx = ctx
        self.store = ctx.store
        self.notes = load_notes(ctx.store, ctx.log)
        self.live = {i: n for i, n in self.notes.items() if folder(ctx.store, n) != "archive"}
        self.names = ctx.store.names()
        self.stems = {n.path.stem.lower(): n.path.stem for n in self.notes.values()}
        self.excl = exclusion_index(ctx.cfg)

    def blocked(self, note_id: str) -> bool:
        """lint 제외가 있고 그 뒤 노트가 바뀌지 않았다 (D76)."""
        times = exclusion_times(self.excl.get(note_id, []), self.ctx.now.tzinfo, ("lint",))
        if not times:
            return False
        note = self.notes.get(note_id)
        modified = to_date(note.meta.get("modified")) if note is not None else None
        return modified is None or modified <= max(times).date()


# ---- 규칙 점검 (보고만) ----

def rule_notes(v: _View) -> List[str]:
    out = []
    linked: Set[str] = set()
    for n in v.notes.values():
        linked |= {t.lower() for t in link_targets(n.body)}
    orphans = sorted(n.path.stem for n in v.live.values()
                     if note_type(n) not in SKIP_TYPES and n.path.stem.lower() not in linked)
    if orphans:
        out.append(f"lint: 고아 노트 {len(orphans)}개 ({', '.join(orphans[:SHOW])}{' …' if len(orphans) > SHOW else ''})")
    seen: Dict[str, List[str]] = {}
    for p in v.store.files:
        rel = v.store.rel(p)
        if p.stem.lower() == "index" or rel.startswith(("topics/", "reports/")):
            continue
        seen.setdefault(p.stem.lower(), []).append(rel)
    dups = sorted(", ".join(sorted(paths)) for paths in seen.values() if len(paths) > 1)
    if dups:
        out.append(f"lint: 겹치는 파일 이름 {len(dups)}개 ({'; '.join(dups[:SHOW])})")
    wrong_tier = sorted(v.store.rel(n.path) for n in v.live.values()
                        if folder(v.store, n) in ("base", "important") and n.meta.get("tier") != folder(v.store, n))
    no_reason = sorted(v.store.rel(n.path) for n in v.notes.values()
                       if folder(v.store, n) == "archive" and not n.meta.get("archived_reason"))
    if wrong_tier:
        out.append(f"lint: 폴더와 tier가 다른 노트 {len(wrong_tier)}개 ({', '.join(wrong_tier[:SHOW])})")
    if no_reason:
        out.append(f"lint: 보관 사유가 없는 보관 노트 {len(no_reason)}개 ({', '.join(no_reason[:SHOW])})")
    return out


def broken_links(v: _View) -> Dict[str, List[str]]:
    """살아 있는 노트 id → 깨진 링크 이름들."""
    out: Dict[str, List[str]] = {}
    for n in v.live.values():
        bad = [t for t in link_targets(n.body) if t.lower() not in v.names]
        if bad:
            out[n.id] = list(dict.fromkeys(bad))
    return out


# ---- 후보 쌍 ----

def _last_lint(ctx: RunContext) -> Optional[date]:
    data = read_json(state_dir(ctx.cfg) / "last-lint.json") or {}
    return to_date(data.get("date"))


def candidate_pairs(v: _View, since: Optional[date]) -> Dict[FrozenSet[str], str]:
    """쌍 → 겹치는 것. 충돌 사본 의심 먼저, 그다음 지난 lint 뒤 바뀐 노트 × 같은 묶음의 비슷한 노트."""
    pairs: Dict[FrozenSet[str], str] = {}
    by_path = {p: i for i, p in v.store.ids.items()}
    eligible = {i: n for i, n in v.live.items() if note_type(n) not in SKIP_TYPES and not v.blocked(i)}
    siblings: Dict[Path, Set[str]] = {}
    for p in v.store.files:
        siblings.setdefault(p.parent, set()).add(p.name)
    for p, kind in sorted(v.store.copy_kinds.items()):
        if kind != SUSPECT:
            continue
        orig = original_name(p.name, siblings.get(p.parent, set()))
        a, b = by_path.get(p), by_path.get(p.parent / orig) if orig else None
        if a in eligible and b in eligible and a != b:
            pairs[frozenset((a, b))] = "충돌 사본 의심"
    changed = sorted((n for n in eligible.values()
                      if since is None or (to_date(n.meta.get("modified")) or date.min) > since), key=lambda n: n.id)
    for c in changed:
        ct = _tokens(c)
        for o in sorted(eligible.values(), key=lambda n: n.id):
            if o.id == c.id or group_label(note_type(o)) != group_label(note_type(c)):
                continue
            common = ct & _tokens(o)
            key = frozenset((c.id, o.id))
            if common and key not in pairs:
                pairs[key] = ", ".join(sorted(common))
            if len(pairs) >= LINT_PAIRS:
                return pairs
    return pairs


def build_prompt(v: _View, pairs: Dict[FrozenSet[str], str], tags: Dict[str, int],
                 broken: Dict[str, List[str]], exclusions: List[dict]) -> str:
    def side(i: str) -> str:
        return f"{i} ({v.store.rel(v.live[i].path)})"
    rows = "\n".join(f"- {side(a)} ↔ {side(b)} | {why}" for (a, b), why in
                     sorted(((tuple(sorted(k)), w) for k, w in pairs.items()))) or "(없음)"
    tag_text = ", ".join(f"{t}: {n}" for t, n in sorted(tags.items())) or "(없음)"
    stems = sorted(v.stems.values())
    links = "\n".join(f"- {i}: [[{t}]] → {', '.join(difflib.get_close_matches(t, stems, 3, 0.5)) or '비슷한 이름 없음'}"
                      for i, ts in sorted(broken.items()) for t in ts) or "(없음)"
    ex = "\n".join(f"- {_one(x.get('title'))}: {_one(x.get('reason')) or '이유 없음'}" for x in exclusions) or "(없음)"
    text = TEMPLATE.read_text(encoding="utf-8")
    for key, value in (("today", v.ctx.today), ("brain", str(v.ctx.cfg.brain_root)), ("pairs", rows),
                       ("tags", tag_text), ("links", links), ("exclusions", ex)):
        text = text.replace("{{" + key + "}}", value)
    return text[:PROMPT_CHARS]


# ---- 응답 검사 ----

class _Checker:
    def __init__(self, v: _View, plan: Plan, pairs: Dict[FrozenSet[str], str], broken: Dict[str, List[str]]):
        self.v, self.plan, self.pairs, self.broken = v, plan, pairs, broken

    def _err(self, text: str) -> None:
        self.plan.errors.append(text)

    def _free(self, note_id: str, where: str, removing: bool = False) -> bool:
        """이 판단이 그 노트를 쓸 수 있는가. removing이면 보관해 없애는 쪽이라 보호(facts.protected)도 본다 (#5)."""
        if note_id not in self.v.notes:
            self._err(f"{where}: 없는 노트 id ({note_id})")
        elif note_id not in self.v.live:
            self._err(f"{where}: 보관된 노트 ({note_id})")
        elif self.v.blocked(note_id):
            self._err(f"{where}: 사용자가 뺀 뒤 바뀌지 않은 노트 ({note_id})")
        elif not self.plan.free(note_id):
            self._err(f"{where}: 이미 다른 판단이 쓰는 노트 ({note_id})")
        elif removing and protected(self.v.live[note_id]):
            self._err(f"{where}: {protected(self.v.live[note_id])} 노트는 자동으로 없애지 않음 ({note_id})")
        else:
            return True
        return False

    def _update(self, op: dict, where: str, group: Optional[str] = None) -> bool:
        try:
            parse_op(op)
        except OpError as e:
            self._err(f"{where}: {e}")
            return False
        self.plan.add_update(op, op["reason"], group=group)
        return True

    def merge(self, item: dict) -> int:
        keep, drop = str(item.get("keep")), str(item.get("drop"))
        where = f"합치기 {keep}←{drop}"
        if keep == drop:
            self._err(f"{where}: 같은 노트")
            return 0
        if frozenset((keep, drop)) not in self.pairs:
            self._err(f"{where}: 후보 쌍이 아님")
            return 0
        if not (self._free(keep, where) and self._free(drop, where, removing=True)):
            return 0
        note = self.v.live[keep]
        meta: dict = {"supersedes": [s for s in id_list(note.meta.get("supersedes")) if s != drop] + [drop]}
        if _one(item.get("summary")):
            meta["summary"] = _one(item.get("summary"))
        body = item.get("body") if isinstance(item.get("body"), str) and item.get("body").strip() else None
        reason = _one(item.get("reason"))
        group = f"merge:{drop}"  # keep을 고치지 못하면 drop을 보관하지 않는다 (#3)
        if not self._update({"op": "update", "id": keep, "meta": meta, "body": body, "reason": reason}, where, group):
            return 0
        self.plan.add_archive(drop, "대체", f"{note.path.stem}에 합침: {reason}", group=group)
        return 1

    def contradiction(self, item: dict) -> int:
        bad, keep = str(item.get("archive")), str(item.get("keep"))
        where = f"모순 {bad}"
        if bad == keep or frozenset((bad, keep)) not in self.pairs:
            self._err(f"{where}: 후보 쌍이 아님")
            return 0
        if keep not in self.v.live or self.plan.claimed.get(keep) == "archive":
            self._err(f"{where}: 남길 노트가 없거나 이 계획이 보관함 ({keep})")
            return 0
        if not self._free(bad, where, removing=True):
            return 0
        self.plan.add_archive(bad, "모순", _one(item.get("reason")))
        self.plan.claim(keep, "keep")  # 뒤 판단이 남길 노트를 없애지 않게
        return 1

    def tag_merge(self, item: dict, tags: Dict[str, int], budget: List[int]) -> int:
        frm = {t.strip().lstrip("#").lower() for t in id_list(item.get("from"))}
        to = _one(item.get("to")).lstrip("#")
        known = {t.lower() for t in tags}
        unknown = sorted(frm - known)
        if not to or not frm or unknown:
            self._err(f"태그 합치기 → {to or '?'}: 없는 태그 ({', '.join(unknown) or '비어 있음'})")
            return 0
        made = 0
        for n in sorted(self.v.live.values(), key=lambda n: n.id):
            old = _tags(n)
            if not any(t.lower() in frm and t != to for t in old):
                continue
            if budget[0] <= 0:
                self.plan.notes.append(f"lint: 태그 합치기({to})의 나머지 노트는 다음 lint에서")
                break
            if not self._free(n.id, f"태그 합치기 {n.id}"):
                continue
            new = list(dict.fromkeys(to if t.lower() in frm else t for t in old))
            if self._update({"op": "update", "id": n.id, "meta": {"tags": new}, "body": None,
                             "reason": _one(item.get("reason")) or f"태그를 {to}로 합침"}, f"태그 합치기 {n.id}"):
                made += 1
                budget[0] -= 1
        return made

    def link_fix(self, item: dict) -> int:
        nid, frm, to = str(item.get("note")), _one(item.get("from")), _one(item.get("to"))
        where = f"링크 고치기 {nid}"
        if frm not in self.broken.get(nid, []):
            self._err(f"{where}: 깨진 링크가 아님 ([[{frm}]])")
            return 0
        target = self.v.stems.get(to.lower())
        if target is None:
            self._err(f"{where}: 없는 노트 이름 ([[{to}]])")
            return 0
        if not self._free(nid, where):
            return 0
        body = self.v.live[nid].body
        pattern = re.compile(r"\[\[(?:[^\]\|#]*/)?" + re.escape(frm) + r"(?=[\]\|#])")
        new_body = pattern.sub("[[" + target, body)
        if new_body == body:
            self._err(f"{where}: 바뀌는 것이 없음")
            return 0
        reason = _one(item.get("reason")) or f"[[{frm}]] → [[{target}]]"
        return int(self._update({"op": "update", "id": nid, "meta": {}, "body": new_body, "reason": reason}, where))


def lint(ctx: RunContext) -> StepResult:
    done = begin(ctx, "lint")
    if done is not None:
        return done
    v = _View(ctx)
    plan = Plan(ctx.store)
    plan.notes.extend(rule_notes(v))
    broken = broken_links(v)
    pairs = candidate_pairs(v, _last_lint(ctx))
    tags: Dict[str, int] = {}
    for n in v.live.values():
        for t in _tags(n):
            tags[t] = tags.get(t, 0) + 1
    counts = {"pairs": len(pairs), "broken_links": sum(len(x) for x in broken.values()), "calls": 0, "merges": 0,
              "contradictions": 0, "tag_notes": 0, "link_fixes": 0}
    if pairs or broken or len(tags) > 1:
        from sb.exclude import active_exclusions
        exclusions = [x for x in active_exclusions(ctx.cfg) if x.get("stage") == "lint"]
        data = ctx.llm(build_prompt(v, pairs, tags, broken, exclusions), RESPONSE_SCHEMA).data
        counts["calls"] = 1
        if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in RESPONSE_SCHEMA["required"]):
            raise BadResponse("lint 응답의 모양이 틀림")
        check = _Checker(v, plan, pairs, broken)
        budget = [LINT_TAG_NOTES]
        for item in data["merges"]:
            counts["merges"] += check.merge(item) if isinstance(item, dict) else 0
        for item in data["contradictions"]:
            counts["contradictions"] += check.contradiction(item) if isinstance(item, dict) else 0
        for item in data["tag_merges"]:
            counts["tag_notes"] += check.tag_merge(item, tags, budget) if isinstance(item, dict) else 0
        for item in data["link_fixes"]:
            counts["link_fixes"] += check.link_fix(item) if isinstance(item, dict) else 0
    total = sum(1 for n in v.notes.values() if folder(v.store, n) == "archive"
                and n.meta.get("archived_reason") == "대체") + counts["merges"]
    if total:  # D34 "합친 중복이 계속 늘면 임베딩"의 근거. 0건이면 보고를 만들지 않는다
        plan.notes.append(f"lint: 이번 합침 {counts['merges']}건, 누적 {total}건")
    result = save_and_commit(ctx, "lint", "lint", plan)
    counts["rejected"] = len(result.errors)
    return StepResult("ok", f"lint: 합침 {counts['merges']} · 모순 {counts['contradictions']} · 태그 "
                            f"{counts['tag_notes']} · 링크 {counts['link_fixes']} · 거부 {len(result.errors)}", counts)
