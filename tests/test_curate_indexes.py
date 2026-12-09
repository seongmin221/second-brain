from __future__ import annotations

import pytest

from curate_util import NOW, RUN, make_cfg, make_ctx, put
from sb.curate import indexes as I
from sb.curate.decisions import read_decisions, write_decisions
from sb.curate.facts import load_notes
from sb.notes import NoteStore
from sb.session_start import CONTEXT_LIMIT, OFF_LINE, SB_GUIDE, build_context

PATTERN_BODY = "## 패턴\n- 작게 나눈다\n## Claude가 적용할 때\n- 작업을 작게 나눠 제안한다\n## 예외\n- 급할 때\n"


def _store(cfg):
    s = NoteStore(cfg.brain_root, RUN, NOW)
    s.scan()
    return s


def _important(cfg, store=None):
    store = store or _store(cfg)
    return I.important_notes(store, load_notes(store))


def test_base_index_groups_and_skips_archive(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "b 교훈", "lesson")
    put(cfg, "base", "a 관찰", "observation", weight=1)
    put(cfg, "projects", "proj", "project")
    put(cfg, "archive", "보관됨", "lesson")
    put(cfg, "important", "장기", "lesson")
    ctx = make_ctx(cfg)
    I.rebuild_indexes(ctx)
    text = (cfg.brain_root / "base" / "index.md").read_text()
    assert text.startswith(I.BASE_HEAD.rstrip("\n"))
    assert text.index("## 관찰") < text.index("## 지식") < text.index("## 일지")
    assert "[[b 교훈]] — b 교훈 요약" in text and "[[proj]]" in text
    assert "보관됨" not in text and "장기" not in text.split("\n", 1)[1].replace("단기", "")


def test_important_index_two_parts(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "important", "작게 나누기", "pattern", body=PATTERN_BODY, kind="작업 방식")
    put(cfg, "important", "su 사용", "correction", body="sudo 대신 su를 안내한다\n")
    put(cfg, "important", "Z 지식", "fact", body="긴 본문\n")
    put(cfg, "important", "A 고정", "fact", pinned=True)
    text, fits = I.render_important(_important(cfg), I.lines_cap(0))
    assert fits
    head, knowledge = text.split("## 지식")
    assert "- **[[작게 나누기]]**: 작게 나누기 요약\n  - 작업을 작게 나눠 제안한다" in head
    assert "## 예외" not in head and "급할 때" not in head
    assert "  sudo 대신 su를 안내한다" in head
    assert knowledge.index("[[A 고정]]") < knowledge.index("[[Z 지식]]") and "긴 본문" not in knowledge


def _many(cfg, n, body_lines):
    for i in range(n):
        put(cfg, "important", f"패턴 {i:02d}", "pattern", kind="작업 방식",
            body="## Claude가 적용할 때\n" + "".join(f"- 줄 {j}\n" for j in range(body_lines[i % len(body_lines)])))


def test_important_index_shortens_long_items_first(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "important", "긴 것", "pattern", body="## Claude가 적용할 때\n" + "- 긴 줄\n" * 30)
    put(cfg, "important", "짧은 것", "pattern", body="## Claude가 적용할 때\n- 짧음\n")
    notes = _important(cfg)
    full, fits = I.render_important(notes, 100)
    assert fits and "긴 줄" in full
    text, fits = I.render_important(notes, 10)
    assert fits and "긴 줄" not in text and "  - 짧음" in text


def test_important_index_reports_overflow(tmp_path):
    cfg = make_cfg(tmp_path)
    for i in range(30):
        put(cfg, "important", f"지식 {i:02d}", "fact")
    store = _store(cfg)
    text, fits = I.render_important(_important(cfg, store), 10)
    assert not fits and text.count("[[지식") == 30
    ctx = make_ctx(cfg)
    r = I.rebuild_indexes(ctx)
    assert r.counts["important_fits"] is True   # 기본 상한 180줄 안
    assert I.write_important(store, load_notes(store), -9) is False   # 상한을 넘어도 파일은 쓴다(같은 글이라 그대로)
    assert (cfg.brain_root / "important" / "index.md").read_text().count("[[지식") == 30


def test_lines_raised(tmp_path):
    cfg = make_cfg(tmp_path)
    assert I.lines_cap(2) == I.INDEX_LINES + 40
    for i in range(190):
        put(cfg, "important", f"지식 {i:03d}", "fact", summary="s")
    ctx = make_ctx(cfg)
    assert I.rebuild_indexes(ctx).counts["important_fits"] is False
    write_decisions(cfg, {**read_decisions(cfg), "lines_raised": ["q1"]}, ctx.today)
    assert I.rebuild_indexes(make_ctx(cfg)).counts["important_fits"] is True


def test_chars_cap_matches_session_start():
    assert I.INDEX_CHARS + len(SB_GUIDE) + len(OFF_LINE) + len(I.INDEX_HEADER) + I.STATE_CHARS == CONTEXT_LIMIT
    assert I.INDEX_LINES + I.STATE_LINES == 200


def test_topics_and_stale_topic(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "a", "lesson", tags=["Python", "#git"])
    put(cfg, "base", "b", "lesson", tags=["python"])
    put(cfg, "archive", "c", "lesson", tags=["보관만"])
    (cfg.brain_root / "topics").mkdir(exist_ok=True)
    (cfg.brain_root / "topics" / "옛 태그.md").write_text("# 옛 태그\n- [[x]]\n")
    I.rebuild_indexes(make_ctx(cfg))
    py = (cfg.brain_root / "topics" / "python.md").read_text()
    assert "[[a]]" in py and "[[b]]" in py
    assert (cfg.brain_root / "topics" / "git.md").exists()
    assert not (cfg.brain_root / "topics" / "보관만.md").exists()
    assert "(이 태그를 쓰는 노트 없음)" in (cfg.brain_root / "topics" / "옛 태그.md").read_text()
    assert len(list((cfg.brain_root / "views").glob("*.base"))) == 6


def test_rebuild_writes_only_changed(tmp_path, monkeypatch):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "a", "lesson", tags=["t"])
    put(cfg, "important", "p", "pattern", body=PATTERN_BODY)
    assert I.rebuild_indexes(make_ctx(cfg)).counts["changed"] > 0
    calls = []
    monkeypatch.setattr(I, "atomic_write_text", lambda *a, **k: calls.append(a))
    r = I.rebuild_indexes(make_ctx(cfg))
    assert calls == [] and r.counts["changed"] == 0


def test_never_overwrites_note(tmp_path):
    cfg = make_cfg(tmp_path)
    put(cfg, "base", "index", "lesson", note_id="n-index")
    before = (cfg.brain_root / "base" / "index.md").read_text()
    ctx = make_ctx(cfg)
    r = I.rebuild_indexes(ctx)
    assert (cfg.brain_root / "base" / "index.md").read_text() == before
    assert r.counts["refused"] == 1 and any("base/index.md" in n["text"] for n in ctx.report.notes)


@pytest.mark.parametrize("n", [5, 60])
def test_session_start_reads_generated_index(tmp_path, n):
    cfg = make_cfg(tmp_path)
    _many(cfg, n, [3, 12])
    I.rebuild_indexes(make_ctx(cfg))
    text, warns = build_context(cfg, None, collection_off=True, sb_home=tmp_path / "home")
    assert "## 장기기억\n# 장기기억" in text and "[[패턴 00]]" in text
    assert len(text) <= CONTEXT_LIMIT
    fits = I.render_important(_important(cfg), I.lines_cap(0))[1]
    if fits:  # 상한 안이면 SessionStart가 자르지 않는다
        assert not any("줄임" in w for w in warns)
