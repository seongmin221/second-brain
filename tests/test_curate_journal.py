from __future__ import annotations

import json
from datetime import timedelta

import pytest

from curate_util import NOW, make_cfg, make_ctx, put
from sb import fsio
from sb.curate import journal as J
from sb.messenger import Question, open_questions
from sb.notes import NoteStore
from sb.state import StateError

DOS = ["create", "update", "archive", "move_tier"]


@pytest.fixture
def env(tmp_path):
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "base", "있는 노트", "lesson", age=10, body="본문\n")
    return cfg, nid


def _plan(ctx, nid, do):
    plan = J.Plan(ctx.store)
    if do == "create":
        plan.add_create({"op": "create", "type": "pattern", "title": "새 패턴", "summary": "s", "body": "b\n",
                         "meta": {"kind": "성향"}, "reason": "r", "project": None}, "만듦")
    elif do == "update":
        plan.add_update({"op": "update", "id": nid, "meta": {"summary": "새 요약"}, "body": None, "reason": "r"}, "고침")
    elif do == "archive":
        plan.add_archive(nid, "미사용", "90일 동안 안 씀")
    else:
        plan.add_move(nid, "important", "자주 씀")
    return plan


def _notes(cfg):
    out = {}
    for p in sorted(cfg.brain_root.rglob("*.md")):
        out[p.relative_to(cfg.brain_root).as_posix()] = p.read_text()
    return out


def _versions(cfg):
    return sorted(p.name for p in (cfg.brain_root / "archive" / "versions").rglob("*.json")) \
        if (cfg.brain_root / "archive" / "versions").is_dir() else []


def _counting(monkeypatch):
    calls = {"n": 0}
    real = fsio.atomic_write_text

    def fn(*a, **kw):
        calls["n"] += 1
        return real(*a, **kw)
    import sb.notes
    monkeypatch.setattr(sb.notes, "atomic_write_text", fn)
    return calls


@pytest.mark.parametrize("do", DOS)
def test_commit_fresh(env, do):
    cfg, nid = env
    ctx = make_ctx(cfg)
    r = J.save_and_commit(ctx, "promote", "promote", _plan(ctx, nid, do))
    assert [a.action for a, _ in r.done] == [do] and r.errors == []
    item = ctx.report.items[0]
    assert (item.stage, item.action) == ("promote", do)
    assert (item.version is None) == (do == "create")
    j = J.read_journal(cfg, ctx.today)
    assert j.pending is None and j.done == ["promote"]
    saved = json.loads((cfg.brain_root / "state" / "reports" / f"{ctx.today}.json").read_text())
    assert len(saved["items"]) == 1


@pytest.mark.parametrize("do", DOS)
def test_commit_twice_no_writes(env, do, monkeypatch):
    cfg, nid = env
    ctx = make_ctx(cfg)
    plan = _plan(ctx, nid, do)
    pending = plan.to_pending("promote", "promote", ctx)
    J.commit(ctx, J.read_journal(cfg, ctx.today), pending)
    notes, versions = _notes(cfg), _versions(cfg)
    calls = _counting(monkeypatch)
    ctx2 = make_ctx(cfg, run_id="run-2")  # 새 프로세스
    r = J.commit(ctx2, J.read_journal(cfg, ctx2.today), pending)
    assert calls["n"] == 0 and _notes(cfg) == notes and _versions(cfg) == versions
    assert len(ctx2.report.items) == 1 and r.done[0][0].version == ctx.report.items[0].version
    assert r.done[0][0].prev_path == ctx.report.items[0].prev_path


@pytest.mark.parametrize("do", DOS)
def test_commit_after_note_written(env, do):
    """노트만 바뀌고(보고·journal 없이) 끊긴 뒤 → 다시 쓰지 않고, 항목 version은 그때 사본."""
    cfg, nid = env
    ctx = make_ctx(cfg)
    pending = _plan(ctx, nid, do).to_pending("promote", "promote", ctx)
    first = J.apply_action(ctx.store, pending["actions"][0])
    versions = _versions(cfg)
    ctx2 = make_ctx(cfg, run_id="run-2")
    r = J.commit(ctx2, J.read_journal(cfg, ctx2.today), pending)
    assert _versions(cfg) == versions
    got = r.done[0][0]
    assert (got.action, got.note_id, got.path, got.version, got.prev_path) == \
           (first.action, first.note_id, first.path, first.version, first.prev_path)


@pytest.mark.parametrize("do", ["update", "archive", "move_tier"])
def test_version_only_saved_then_redo(env, do):
    """고치기 전 사본만 쓰고 끊김 → 노트가 그대로라 다시 한다. 같은 내용의 사본이 둘."""
    cfg, nid = env
    ctx = make_ctx(cfg)
    pending = _plan(ctx, nid, do).to_pending("promote", "promote", ctx)
    note = ctx.store.get(nid)
    ctx.store._save_version(nid, do, note.path, note.path.read_text())
    J.commit(ctx, J.read_journal(cfg, ctx.today), pending)
    contents = [json.loads(p.read_text())["content"] for p in (cfg.brain_root / "archive" / "versions").rglob("*.json")]
    assert len(contents) == 2 and contents[0] == contents[1]


def test_op_error_kept(env):
    cfg, nid = env
    ctx = make_ctx(cfg)
    plan = J.Plan(ctx.store)
    plan.add_archive("없는-id", "미사용", "r")
    plan.add_archive(nid, "미사용", "r")
    r = J.save_and_commit(ctx, "usage_archive", "archive", plan)
    assert len(r.done) == 1 and r.errors and r.errors[0].startswith("적용 1:")
    assert any("거부 1건" in n["text"] for n in ctx.report.notes)


def test_oserror_aborts_and_reports(env, monkeypatch):
    cfg, nid = env
    other = put(cfg, "base", "다른 노트", "lesson", age=10)
    ctx = make_ctx(cfg)
    plan = J.Plan(ctx.store)
    plan.add_archive(nid, "미사용", "r")
    plan.add_archive(other, "미사용", "r")
    import sb.notes
    real = sb.notes.move
    state = {"n": 0}

    def flaky(src, dst):
        state["n"] += 1
        if state["n"] == 2:
            raise OSError("디스크 가득")
        return real(src, dst)
    monkeypatch.setattr(sb.notes, "move", flaky)
    with pytest.raises(J.CurateAborted) as e:
        J.save_and_commit(ctx, "usage_archive", "archive", plan)
    assert len(e.value.applied) == 1 and isinstance(e.value, sb.notes.ApplyAborted)
    saved = json.loads((cfg.brain_root / "state" / "reports" / f"{ctx.today}.json").read_text())
    assert [i["note_id"] for i in saved["items"]] == [nid]
    assert J.read_journal(cfg, ctx.today).pending is not None
    monkeypatch.setattr(sb.notes, "move", real)
    ctx2 = make_ctx(cfg, run_id="run-2")
    assert J.begin(ctx2, "usage_archive") is not None   # 남은 계획을 끝내고 오늘 끝남
    assert {i.note_id for i in ctx2.report.items} == {nid, other}


def test_begin_skips_done_today(env):
    cfg, nid = env
    ctx = make_ctx(cfg)
    assert J.begin(ctx, "promote") is None
    J.save_and_commit(ctx, "promote", "promote", J.Plan(ctx.store))
    assert J.begin(make_ctx(cfg, run_id="r2"), "promote").message == "오늘 이미 함"
    tomorrow = make_ctx(cfg, run_id="r3", now=NOW + timedelta(days=1))
    assert J.begin(tomorrow, "promote") is None


def test_begin_finishes_other_steps_pending(env):
    cfg, nid = env
    ctx = make_ctx(cfg)
    journal = J.read_journal(cfg, ctx.today)
    journal.pending = _plan(ctx, nid, "move_tier").to_pending("promote", "promote", ctx)
    J.write_journal(cfg, journal)
    ctx2 = make_ctx(cfg, run_id="r2")
    assert J.begin(ctx2, "patterns") is None
    j = J.read_journal(cfg, ctx2.today)
    assert j.pending is None and j.done == ["promote"]
    assert [i.stage for i in ctx2.report.items] == ["promote"]


def test_old_date_pending_not_marked_done_today(env):
    cfg, nid = env
    yesterday = make_ctx(cfg, now=NOW - timedelta(days=1))
    journal = J.read_journal(cfg, yesterday.today)
    journal.pending = _plan(yesterday, nid, "archive").to_pending("usage_archive", "archive", yesterday)
    J.write_journal(cfg, journal)
    ctx = make_ctx(cfg, run_id="r2")
    assert J.begin(ctx, "usage_archive") is None   # 어제 몫을 끝냈고 오늘 몫은 아직
    assert J.read_journal(cfg, ctx.today).done == []
    assert [i.note_id for i in ctx.report.items] == [nid]


def test_questions_recorded_once(env):
    cfg, nid = env
    ctx = make_ctx(cfg)
    plan = J.Plan(ctx.store)
    plan.add_question(Question("demote-20261209-ab12", "demote", "내릴까요?", (("demote", "내리기"),), {"note_id": nid}))
    pending = plan.to_pending("usage_archive", "archive", ctx)
    J.commit(ctx, J.read_journal(cfg, ctx.today), pending)
    J.commit(make_ctx(cfg, run_id="r2"), J.read_journal(cfg, ctx.today), pending)
    assert [q.qid for q in open_questions(cfg)] == ["demote-20261209-ab12"]


def test_broken_journal_raises(env):
    cfg, _ = env
    path = J.journal_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{bad")
    with pytest.raises(StateError):
        J.begin(make_ctx(cfg), "patterns")
