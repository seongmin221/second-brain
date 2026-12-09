"""2c 리뷰 1의 지적을 재현하고 고친 뒤 불변식을 고정하는 표 테스트.

묶음 X: 실패의 단위는 노트·질문·action 하나다. 노트 하나를 읽지 못하는 것은 그 항목의 오류이고 단계는 ok다.
        단계 전체 실패는 쓰기 I/O(OSError → ApplyAborted 계약)뿐이다.
#3: 두 노트를 바꾸는 효과는 목표 쪽(X 올림·합쳐 남길 노트 고침)이 되어야 대가 쪽(Y 내림·drop 보관)을 한다.
#4·#6: 한 계획 안에서 이미 정한 노트·관찰은 뒤 선택이 다시 고르지 않는다.
#5: 자동 정리는 보호된 노트(pinned)를 보관하거나 내리지 않는다. 판정은 facts.protected 하나다.
"""
from __future__ import annotations

import pytest

from curate_util import NOW, TODAY, FakeLlm, make_cfg, make_ctx, obs, put, session, use
from sb.curate import answers as A
from sb.curate import journal as J
from sb.curate.decisions import read_decisions
from sb.messenger import Question, mark_answered, open_questions, record_question
from sb.notes import NoteStore

BROKEN = {"frontmatter": "---\nid: X\nsummary: [\n---\n", "utf8": b"\xff\xfe\x00broken", "deleted": None}


def _break(path, cause):
    content = BROKEN[cause]
    if content is None:
        path.unlink()
    elif isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)


def _top(cfg, nid):
    for p in cfg.brain_root.rglob("*.md"):
        try:
            if f"id: {nid}\n" in p.read_text():
                return p.relative_to(cfg.brain_root).parts[0]
        except UnicodeDecodeError:
            continue
    return None


# ---- 묶음 X: 다시 적용 중 노트 하나를 읽지 못함 (#2) ----

@pytest.mark.parametrize("cause", ["frontmatter", "utf8", "deleted"])
@pytest.mark.parametrize("do", ["update", "archive", "move_tier"])
def test_reapply_unreadable_note_is_item_error(tmp_path, do, cause):
    """이미 적용된 action의 노트가 (스캔 뒤) 읽을 수 없게 됨 → 그 action만 오류, 다른 action은 적용, 단계는 끝난다."""
    cfg = make_cfg(tmp_path)
    a = put(cfg, "base", "깨질 노트", "lesson", age=10)
    b = put(cfg, "base", "멀쩡한 노트", "lesson", age=10)
    ctx = make_ctx(cfg)
    plan = J.Plan(ctx.store)
    if do == "update":
        plan.add_update({"op": "update", "id": a, "meta": {"summary": "새"}, "body": None, "reason": "r"}, "고침")
    elif do == "archive":
        plan.add_archive(a, "미사용", "r")
    else:
        plan.add_move(a, "important", "r")
    plan.add_archive(b, "미사용", "r")
    pending = plan.to_pending("usage_archive", "archive", ctx)
    J.apply_action(ctx.store, pending["actions"][0])        # 첫 action만 되고 끊김
    ctx2 = make_ctx(cfg, run_id="r2")                        # 다음 실행이 스캔한 뒤
    _break(ctx2.store.ids[a], cause)                         # 사용자가 그 노트를 고치다 깨뜨림
    r = J.commit(ctx2, J.read_journal(cfg, ctx2.today), pending)
    assert [x.note_id for x, _ in r.done] == [b]
    assert len(r.errors) == 1 and r.errors[0].startswith("적용 1:")
    assert J.read_journal(cfg, ctx2.today).pending is None


# ---- 묶음 X: 버튼 답 다시 확인·처리기에서 노트 하나를 읽지 못함 (#7, #8) ----

def _skip_question(cfg, x, y, with_sessions):
    payload = {"x": x, "y": y, "x_title": "올릴 교정", "y_title": "장기", "reason": "r"}
    if with_sessions:
        payload["x_sessions"] = ["s1"]
    q = Question("promote_full-20261209-skip", "promote_full", "질문", A.PROMOTE_FULL_OPTIONS, payload)
    record_question(cfg, q)
    return q


@pytest.fixture
def broken_get(monkeypatch):
    """스캔 뒤 노트 파일이 깨진 것과 같다: 그 id를 읽으면 FrontmatterError."""
    from sb.frontmatter import FrontmatterError
    broken = set()
    real = NoteStore.get

    def get(self, note_id):
        if note_id in broken:
            raise FrontmatterError("깨짐")
        return real(self, note_id)
    monkeypatch.setattr(NoteStore, "get", get)
    return broken


def test_handler_skip_on_unreadable_note(tmp_path, broken_get):
    cfg = make_cfg(tmp_path)
    x = put(cfg, "base", "올릴 교정", "correction", sessions=["s1"])
    y = put(cfg, "important", "장기", "lesson")
    q = _skip_question(cfg, x, y, with_sessions=False)
    broken_get.add(x)
    line = A.handle(cfg, q, "skip", NOW)
    d = read_decisions(cfg)
    assert "올리지 않음" in line and d["skip"][x]["date"] == TODAY and q.qid in d["applied"]


def test_skip_uses_sessions_from_question(tmp_path, broken_get):
    """"올리지 않음"은 질문 때(사용자가 본 때)의 세션을 기록한다. 노트를 다시 읽지 않는다."""
    cfg = make_cfg(tmp_path)
    x = put(cfg, "base", "올릴 교정", "correction", sessions=["s1", "s2"])
    q = _skip_question(cfg, x, "y", with_sessions=True)
    broken_get.add(x)
    A.handle(cfg, q, "skip", NOW)
    assert read_decisions(cfg)["skip"][x]["sessions"] == ["s1"]


def test_recheck_one_bad_question_does_not_stop_others(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    imp = put(cfg, "important", "내릴 노트", "lesson")
    good = Question("demote-20261209-good", "demote", "q", A.DEMOTE_OPTIONS, {"note_id": imp, "title": "내릴 노트"})
    bad = Question("demote-20261209-bad1", "demote", "q", A.DEMOTE_OPTIONS, {"note_id": "x", "title": "x"})
    for q in (bad, good):
        record_question(cfg, q)
        assert mark_answered(cfg, q.qid, "demote", "U1", NOW)
    real = A.apply_effect

    def effect(cfg_, store, q, value, day):
        if q.qid == bad.qid:
            from sb.notes import OpError
            raise OpError("이 답만 늘 실패")
        return real(cfg_, store, q, value, day)
    monkeypatch.setattr(A, "apply_effect", effect)
    logs = []
    done = A.recheck_answers(cfg, NOW, logs.append)
    assert done == [good.qid] and _top(cfg, imp) == "base"
    assert any(bad.qid in l and "실패" in l for l in logs)
    assert bad.qid not in read_decisions(cfg)["applied"]   # 고쳐지면 다음 실행이 마저 한다


# ---- #3: 바꾸기는 X가 올라가야 Y를 내린다 ----

@pytest.mark.parametrize("x_state", ["archived", "name_taken", "unreadable"])
def test_swap_does_not_demote_when_x_cannot_go_up(tmp_path, x_state, broken_get):
    cfg = make_cfg(tmp_path)
    x = put(cfg, "base", "올릴 것", "lesson")
    y = put(cfg, "important", "내릴 것", "lesson")
    s = NoteStore(cfg.brain_root, "setup", NOW)
    s.scan()
    if x_state == "archived":
        s.archive(x, "미사용")
    elif x_state == "name_taken":
        put(cfg, "important", "올릴 것", "fact", note_id="other")
    else:
        broken_get.add(x)
    q = Question("promote_full-20261209-swap", "promote_full", "q", A.PROMOTE_FULL_OPTIONS,
                 {"x": x, "y": y, "x_title": "올릴 것", "y_title": "내릴 것", "reason": "r", "x_sessions": []})
    record_question(cfg, q)
    line = A.handle(cfg, q, "swap", NOW)
    assert _top(cfg, y) == "important" and "올리지 못함" in line
    assert q.qid in read_decisions(cfg)["applied"]


def test_merge_does_not_archive_drop_when_keep_update_fails(tmp_path):
    """합치기(update keep + archive drop)는 한 묶음: keep을 고치지 못하면 drop을 보관하지 않는다."""
    cfg = make_cfg(tmp_path)
    keep = put(cfg, "base", "남길 것", "howto")
    drop = put(cfg, "base", "합칠 것", "howto")
    ctx = make_ctx(cfg)
    plan = J.Plan(ctx.store)
    plan.add_update({"op": "update", "id": keep, "meta": {"supersedes": [drop]}, "body": "합침\n", "reason": "r"},
                    "합침", group="merge")
    plan.add_archive(drop, "대체", "합침", group="merge")
    ctx.store.ids[keep].unlink()                             # 계획 뒤 keep이 사라짐
    r = J.save_and_commit(ctx, "lint", "lint", plan)
    assert r.done == [] and len(r.errors) == 2 and _top(cfg, drop) == "base"


# ---- #4: 방금 올린 노트를 내릴 후보로 고르지 않는다 ----

def test_full_question_never_picks_note_promoted_in_same_plan(tmp_path, monkeypatch):
    import sb.curate.promotion as PR
    cfg = make_cfg(tmp_path)
    for sid in ("s1", "s2", "s3"):
        session(cfg, sid)
    u = put(cfg, "important", "자주 쓰는 장기", "lesson", age=60)
    use(cfg, u, "marked", 2)
    c1 = put(cfg, "base", "교정 하나", "correction", sessions=["s1", "s2", "s3"])
    c2 = put(cfg, "base", "교정 둘", "correction", sessions=["s1", "s2"])
    monkeypatch.setattr(PR, "important_fits", lambda notes, raised: len(notes) <= 2)
    llm = FakeLlm(lambda p, s: {"decisions": [{"id": i, "promote": True, "reason": "r"} for i in (c1, c2)]})
    PR.promote(make_ctx(cfg, llm))
    assert _top(cfg, c1) == "important"
    [q] = open_questions(cfg)
    assert q.payload["x"] == c2 and q.payload["y"] == u


# ---- #6: 관찰 하나는 많아야 패턴 하나의 근거다 ----

BODY = "## 패턴\n- a\n## Claude가 적용할 때\n- b\n## 예외\n- 아직 없음\n"


def _new(title, ev, kind="작업 방식"):
    return {"title": title, "summary": "s", "kind": kind, "body": BODY, "evidence": ev, "reason": "r"}


@pytest.fixture
def five_obs(tmp_path):
    cfg = make_cfg(tmp_path)
    for i in range(1, 6):
        session(cfg, f"s{i}")
    ids = [obs(cfg, f"관찰 {i}", sessions=[f"s{i}"], weight=2, age=2) for i in range(1, 6)]
    return cfg, ids


def _patterns(cfg):
    s = NoteStore(cfg.brain_root, "check", NOW)
    s.scan()
    return {s.get(i).path.stem: s.get(i).meta for i in s.ids if s.get(i).meta.get("type") == "pattern"}


def test_two_new_patterns_cannot_share_evidence(five_obs):
    import sb.curate.patterns as PT
    cfg, o = five_obs
    llm = FakeLlm(lambda p, s: {"new": [_new("첫째", o[:3]), _new("둘째", o[:3])], "updates": []})
    r = PT.update_patterns(make_ctx(cfg, llm))
    assert list(_patterns(cfg)) == ["첫째"] and r.counts["rejected"] >= 1


def test_new_pattern_cannot_take_evidence_of_existing_pattern(five_obs):
    import sb.curate.patterns as PT
    cfg, o = five_obs
    put(cfg, "base", "있는 패턴", "pattern", kind="작업 방식", evidence=[o[0]], body=BODY)
    llm = FakeLlm(lambda p, s: {"new": [_new("새 패턴", o[:4])], "updates": []})
    PT.update_patterns(make_ctx(cfg, llm))
    assert _patterns(cfg)["새 패턴"]["evidence"] == o[1:4]


def test_update_cannot_take_evidence_of_new_pattern(five_obs):
    import sb.curate.patterns as PT
    cfg, o = five_obs
    pid = put(cfg, "base", "있는 패턴", "pattern", kind="작업 방식", evidence=[o[4]], body=BODY)
    llm = FakeLlm(lambda p, s: {"new": [_new("새 패턴", o[:3])], "updates": [
        {"id": pid, "add_evidence": [o[0]], "add_counter": [o[1]], "summary": None, "body": None, "reason": "r"}]})
    r = PT.update_patterns(make_ctx(cfg, llm))
    assert _patterns(cfg)["있는 패턴"]["evidence"] == [o[4]] and "counter_evidence" not in _patterns(cfg)["있는 패턴"]
    assert r.counts["rejected"] >= 2


# 관찰 하나는 같은 종류 안에서만 패턴 하나의 근거 (사용자 결정 2026-12-09). 종류를 모르는 옛 패턴은 모든 종류를 차지한다.
# (기존 패턴 종류, 새 패턴 종류, 새 패턴이 그 관찰을 근거로 가질 수 있나)
@pytest.mark.parametrize("old_kind,new_kind,allowed", [
    ("작업 방식", "작업 방식", False),
    ("작업 방식", "성향", True),
    ("성향", "의사결정 방식", True),
    (None, "성향", False),          # 종류 없는 옛 패턴
    ("옛 분류", "성향", False),      # 모르는 종류의 옛 패턴
])
def test_existing_pattern_kind_decides_evidence_sharing(five_obs, old_kind, new_kind, allowed):
    import sb.curate.patterns as PT
    cfg, o = five_obs
    extra = {"kind": old_kind} if old_kind else {}
    put(cfg, "base", "있는 패턴", "pattern", evidence=[o[0]], body=BODY, **extra)
    llm = FakeLlm(lambda p, s: {"new": [_new("새 패턴", o[:4], new_kind)], "updates": []})
    PT.update_patterns(make_ctx(cfg, llm))
    assert (o[0] in _patterns(cfg)["새 패턴"]["evidence"]) == allowed


@pytest.mark.parametrize("kind_a,kind_b,both", [("작업 방식", "작업 방식", False), ("작업 방식", "의사결정 방식", True)])
def test_new_patterns_in_same_response_share_evidence_only_across_kinds(five_obs, kind_a, kind_b, both):
    import sb.curate.patterns as PT
    cfg, o = five_obs
    llm = FakeLlm(lambda p, s: {"new": [_new("첫째", o[:3], kind_a), _new("둘째", o[:3], kind_b)], "updates": []})
    PT.update_patterns(make_ctx(cfg, llm))
    assert sorted(_patterns(cfg)) == (["둘째", "첫째"] if both else ["첫째"])


@pytest.mark.parametrize("new_kind,allowed", [("작업 방식", False), ("성향", True)])
def test_update_and_new_pattern_share_evidence_only_across_kinds(five_obs, new_kind, allowed):
    import sb.curate.patterns as PT
    cfg, o = five_obs
    pid = put(cfg, "base", "있는 패턴", "pattern", kind="작업 방식", evidence=[o[4]], body=BODY)
    llm = FakeLlm(lambda p, s: {"new": [_new("새 패턴", o[:3], new_kind)], "updates": [
        {"id": pid, "add_evidence": [o[0]], "add_counter": [], "summary": None, "body": None, "reason": "r"}]})
    PT.update_patterns(make_ctx(cfg, llm))
    assert (o[0] in _patterns(cfg)["있는 패턴"]["evidence"]) == allowed


def test_unknown_kind_for_new_pattern_is_rejected(five_obs):
    import sb.curate.patterns as PT
    cfg, o = five_obs
    llm = FakeLlm(lambda p, s: {"new": [_new("새 패턴", o[:3], "기타")], "updates": []})
    r = PT.update_patterns(make_ctx(cfg, llm))
    assert _patterns(cfg) == {} and r.counts["rejected"] == 1


# ---- #5: 보호된 노트는 어느 자동 경로도 보관하거나 내리지 않는다 ----

def _lint(cfg, resp):
    import sb.curate.linting as L
    base = {"merges": [], "contradictions": [], "tag_merges": [], "link_fixes": []}
    return L.lint(make_ctx(cfg, FakeLlm(lambda p, s: {**base, **resp})))


@pytest.mark.parametrize("path", ["unused", "supersede", "demote_unused", "demote_full", "full_y", "lint_merge",
                                  "lint_contradiction"])
def test_pinned_note_never_removed_automatically(tmp_path, monkeypatch, path):
    cfg = make_cfg(tmp_path)
    folder = "important" if path in ("demote_unused", "demote_full", "full_y") else "base"
    pinned = put(cfg, folder, "고정 노트", "howto", age=200, pinned=True, tags=["git"])
    if path in ("unused", "demote_unused"):
        from sb.curate.archive import usage_and_archive
        usage_and_archive(make_ctx(cfg))
    elif path == "supersede":
        from sb.curate.archive import usage_and_archive
        put(cfg, "base", "새 노트", "howto", supersedes=[pinned])
        usage_and_archive(make_ctx(cfg))
    elif path == "demote_full":
        import sb.curate.archive as AR
        monkeypatch.setattr(AR, "lines_cap", lambda raised: 1)
        AR.usage_and_archive(make_ctx(cfg))
    elif path == "full_y":
        import sb.curate.promotion as PR
        x = put(cfg, "base", "올릴 것", "lesson")
        use(cfg, x, "marked", 1)
        monkeypatch.setattr(PR, "important_fits", lambda notes, raised: False)
        PR.promote(make_ctx(cfg, FakeLlm(lambda p, s: {"decisions": [{"id": x, "promote": True, "reason": "r"}]})))
    else:
        other = put(cfg, "base", "git 다른 노트", "howto", age=1, tags=["git"])
        if path == "lint_merge":
            _lint(cfg, {"merges": [{"keep": other, "drop": pinned, "summary": "s", "body": "b\n", "reason": "r"}]})
        else:
            _lint(cfg, {"contradictions": [{"archive": pinned, "keep": other, "reason": "r"}]})
    assert _top(cfg, pinned) == folder
    assert not any(pinned in (q.payload.get("note_id"), q.payload.get("y")) for q in open_questions(cfg))


@pytest.mark.parametrize("content,overwritten", [
    ("# 단기기억\n옛 목록\n", True),                       # 목록 파일
    ("---\nid: n1\ntype: lesson\nsummary: s\n---\n", False),   # 노트
    ("---\nid: [\n---\n", False),                        # 읽지 못함: 노트일 수 있다
    (b"\xff\xfe", False),                                  # 디코딩 못함
])
def test_index_never_overwrites_possible_note(tmp_path, content, overwritten):
    from sb.curate.indexes import rebuild_indexes
    cfg = make_cfg(tmp_path)
    path = cfg.brain_root / "base" / "index.md"
    path.write_bytes(content if isinstance(content, bytes) else content.encode())
    before = path.read_bytes()
    rebuild_indexes(make_ctx(cfg))
    assert (path.read_bytes() != before) == overwritten


@pytest.mark.parametrize("step", ["update_patterns", "usage_and_archive", "promote", "rebuild_indexes", "lint"])
def test_each_step_skips_note_unreadable_after_scan(tmp_path, broken_get, step):
    """스캔 뒤 노트 하나를 읽지 못함 → 그 노트만 건너뛰고 단계는 ok, 다른 노트는 처리한다."""
    import sb.curate as C
    cfg = make_cfg(tmp_path)
    bad = put(cfg, "base", "깨진 노트", "lesson", age=200)
    good = put(cfg, "base", "옛 노트", "lesson", age=200)
    broken_get.add(bad)
    llm = FakeLlm(lambda p, s: {})
    ctx = make_ctx(cfg, llm)
    r = getattr(C, step)(ctx)
    assert r.status == "ok"
    assert any(bad in line for line in ctx.logs)
    if step == "usage_and_archive":
        assert _top(cfg, good) == "archive" and _top(cfg, bad) == "base"
