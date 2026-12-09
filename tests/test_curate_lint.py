from __future__ import annotations

import json

import pytest

from curate_util import NOW, FakeLlm, ago, exclude_line, make_cfg, make_ctx, put, ts_ago
from sb.curate import linting as L
from sb.notes import NoteStore


def _resp(**kw):
    data = {"merges": [], "contradictions": [], "tag_merges": [], "link_fixes": []}
    data.update(kw)
    return FakeLlm(lambda p, s: data)


def _store(cfg):
    s = NoteStore(cfg.brain_root, "check", NOW)
    s.scan()
    return s


def _top(cfg, nid):
    return _store(cfg).rel(_store(cfg).ids[nid]).split("/")[0]


def _last_lint(cfg, days):
    path = cfg.brain_root / "state" / "last-lint.json"
    path.write_text(json.dumps({"v": 1, "date": ago(days)}))


@pytest.fixture
def pair(tmp_path):
    """같은 지식을 두 번 적은 쌍(태그가 겹침)."""
    cfg = make_cfg(tmp_path)
    a = put(cfg, "base", "git rebase 방법", "howto", age=30, tags=["git"], body="rebase는 이렇게\n")
    b = put(cfg, "base", "rebase 하는 법", "howto", age=1, tags=["git"], body="rebase 순서\n")
    return cfg, a, b


def test_broken_links_and_orphans_reported(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "가", "lesson", body="[[나]]와 [[없는 노트|별칭]], [[폴더/나#절]]\n")
    put(cfg, "base", "나", "lesson", body="링크 없음\n")
    put(cfg, "base", "다", "lesson")
    put(cfg, "important", "다", "fact", note_id="dup-name")      # 겹치는 이름
    put(cfg, "base", "tier 틀림", "lesson", tier="important")
    llm = _resp()
    ctx = make_ctx(cfg, llm)
    r = L.lint(ctx)
    notes = [n["text"] for n in ctx.report.notes]
    assert any(n.startswith("lint: 고아 노트 4개 (tier 틀림, 가, 다, 다)") for n in notes)
    assert any("겹치는 파일 이름 1개 (base/다.md, important/다.md)" in n for n in notes)
    assert any("폴더와 tier가 다른 노트 1개 (base/tier 틀림.md)" in n for n in notes)
    assert r.counts["broken_links"] == 1 and "[[없는 노트]] →" in llm.prompts[0]


def test_merge_two_items_and_excludable(pair):
    cfg, a, b = pair
    before = {p: p.read_text() for p in cfg.brain_root.rglob("*.md")}
    ctx = make_ctx(cfg, _resp(merges=[{"keep": a, "drop": b, "summary": "합친 요약", "body": "합친 본문\n",
                                       "reason": "같은 방법"}]))
    r = L.lint(ctx)
    assert r.counts["merges"] == 1 and _top(cfg, b) == "archive"
    keep = _store(cfg).get(a)
    assert keep.meta["supersedes"] == [b] and keep.body == "합친 본문\n" and keep.meta["summary"] == "합친 요약"
    items = ctx.report.items
    assert [(i.stage, i.action, i.note_id) for i in items] == [("lint", "update", a), ("lint", "archive", b)]
    assert all(i.version for i in items)
    s = _store(cfg)
    for i in reversed(items):   # 2b 제외와 같은 되돌리기
        s.restore(i.version)
    after = {p: p.read_text() for p in cfg.brain_root.rglob("*.md") if "archive" not in p.parts}
    assert after == {p: t for p, t in before.items()}
    assert any("이번 합침 1건, 누적 1건" in n["text"] for n in ctx.report.notes)


def test_contradiction_archives(pair):
    cfg, a, b = pair
    L.lint(make_ctx(cfg, _resp(contradictions=[{"archive": a, "keep": b, "reason": "낡음"}])))
    assert _top(cfg, a) == "archive" and _store(cfg).get(a).meta["archived_reason"] == "모순"


def test_tag_merge_updates_each_note(tmp_path):
    cfg = make_cfg(tmp_path)
    ids = [put(cfg, "base", f"노트{i}", "lesson", tags=[t, "기타"]) for i, t in enumerate(["Python", "python3", "python"])]
    ctx = make_ctx(cfg, _resp(tag_merges=[{"from": ["Python", "python3"], "to": "python", "reason": "같은 태그"}]))
    r = L.lint(ctx)
    s = _store(cfg)
    assert [s.get(i).meta["tags"] for i in ids] == [["python", "기타"]] * 3
    assert r.counts["tag_notes"] == 2 and len(ctx.report.items) == 2


def test_tag_merge_unknown_tag_rejected(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "노트", "lesson", tags=["a", "b"])
    r = L.lint(make_ctx(cfg, _resp(tag_merges=[{"from": ["없음"], "to": "a", "reason": "r"}])))
    assert r.counts["rejected"] == 1 and r.counts["tag_notes"] == 0


@pytest.mark.parametrize("to,ok", [("진짜 노트", True), ("진짜 노트 아님", False)])
def test_link_fix_only_existing_target(tmp_path, to, ok):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "진짜 노트", "lesson")
    nid = put(cfg, "base", "링크 가진 노트", "lesson", body="보기: [[진짜노트]], [[진짜노트|별칭]]\n")
    r = L.lint(make_ctx(cfg, _resp(link_fixes=[{"note": nid, "from": "진짜노트", "to": to, "reason": "오타"}])))
    body = _store(cfg).get(nid).body
    assert (body == "보기: [[진짜 노트]], [[진짜 노트|별칭]]\n") == ok and r.counts["link_fixes"] == int(ok)


@pytest.mark.parametrize("bad", ["unknown id", "keep==drop", "archived", "not a candidate", "excluded unchanged",
                                 "same note twice"])
def test_lint_rejects(pair, bad):
    cfg, a, b = pair
    other = put(cfg, "base", "관계없는 노트", "fact", age=50)
    merges = {"unknown id": [{"keep": a, "drop": "없는"}], "keep==drop": [{"keep": a, "drop": a}],
              "archived": [{"keep": a, "drop": b}], "not a candidate": [{"keep": a, "drop": other}],
              "excluded unchanged": [{"keep": a, "drop": b}],
              "same note twice": [{"keep": a, "drop": b}, {"keep": b, "drop": a}]}[bad]
    merges = [{"summary": "s", "body": "b\n", "reason": "r", **m} for m in merges]
    if bad == "archived":
        s = _store(cfg)
        s.archive(b, "미사용")
    if bad == "excluded unchanged":
        exclude_line(cfg, b, "lint", "archive", ts_ago(0.5))
    before = {p: p.read_text() for p in cfg.brain_root.rglob("*.md")}
    llm = _resp(merges=merges)
    r = L.lint(make_ctx(cfg, llm))
    # 보관·제외된 노트는 후보 쌍에 들지 않는다: 쌍이 없으면 LLM을 부르지 않고, 불렸으면 그 판단을 거부한다
    assert r.counts["rejected"] >= 1 or (bad in ("archived", "excluded unchanged") and llm.prompts == [])
    if bad == "same note twice":
        assert r.counts["merges"] == 1
    else:
        assert r.counts["merges"] == 0
        assert {p: p.read_text() for p in cfg.brain_root.rglob("*.md")} == before


def test_candidates_only_since_last_lint(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "옛 git 노트", "howto", age=30, tags=["git"])
    put(cfg, "base", "또 옛 git 노트", "howto", age=20, tags=["git"])
    _last_lint(cfg, 7)
    llm = _resp()
    assert L.lint(make_ctx(cfg, llm)).counts["pairs"] == 0
    put(cfg, "base", "새 git 노트", "howto", age=1, tags=["git"])
    put(cfg, "base", "새 교정", "correction", age=1, tags=["git"])    # 묶음(교정)이 달라 지식 노트와 쌍이 아님
    r = L.lint(make_ctx(cfg, llm, now=NOW.replace(day=10), run_id="r2"))
    assert r.counts["pairs"] == 2


def test_suspect_copy_pair_offered(tmp_path):
    cfg = make_cfg(tmp_path)
    a = put(cfg, "base", "메모", "lesson", age=30)
    b = put(cfg, "base", "메모 2", "lesson", age=30)   # id가 다른 iCloud 사본 모양 → 의심
    _last_lint(cfg, 1)
    llm = _resp()
    r = L.lint(make_ctx(cfg, llm))
    assert r.counts["pairs"] == 1 and "충돌 사본 의심" in llm.prompts[0] and a in llm.prompts[0] and b in llm.prompts[0]


def test_no_llm_on_empty_brain(tmp_path):
    cfg = make_cfg(tmp_path)
    llm = _resp()
    ctx = make_ctx(cfg, llm)
    L.lint(ctx)
    assert llm.prompts == [] and ctx.report.is_empty()
