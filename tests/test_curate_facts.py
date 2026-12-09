from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from curate_util import KST, NOW, RUN, ago, exclude_line, make_cfg, put, session, ts_ago, use
from sb.curate import facts as F
from sb.notes import NoteStore


def test_usage_dedup_across_files(tmp_path):
    """2a 계약: 같은 줄(ts·id·event)은 기기 파일이 달라도, 한 파일에 두 번 있어도 한 번."""
    cfg = make_cfg(tmp_path)
    use(cfg, "n1", "applied", 3)
    use(cfg, "n1", "applied", 3)
    use(cfg, "n1", "applied", 3, device="macbook-air")
    use(cfg, "n1", "marked", 2, device="macbook-air")
    u = F.read_usage(cfg.brain_root, KST)
    assert u.score("n1", NOW - timedelta(days=90)) == 4
    assert u.last["n1"] == NOW - timedelta(days=2)


def test_usage_skips_partial_broken_and_hidden(tmp_path):
    cfg = make_cfg(tmp_path)
    path = cfg.brain_root / "usage" / "personal-a.jsonl"
    path.write_text("{bad\n" + json.dumps({"ts": ts_ago(1), "id": "n1", "event": "applied"}) + "\n"
                    + json.dumps({"ts": ts_ago(1), "id": "n2", "event": "applied"}))   # 마지막 줄은 줄바꿈 없음
    (cfg.brain_root / "usage" / ".hidden.jsonl").write_text(
        json.dumps({"ts": ts_ago(1), "id": "n3", "event": "applied"}) + "\n")
    u = F.read_usage(cfg.brain_root, KST)
    assert set(u.events) == {"n1"}


@pytest.mark.parametrize("events,since_days,expected", [
    ([("applied", 10), ("marked", 5)], 30, 4),
    ([("applied", 100)], 90, 0),
    ([("read", 1)], 30, 0),
    ([("marked", 1), ("marked", 2)], 30, 6),
])
def test_usage_score(tmp_path, events, since_days, expected):
    cfg = make_cfg(tmp_path)
    for event, days in events:
        use(cfg, "n1", event, days)
    u = F.read_usage(cfg.brain_root, KST)
    assert u.score("n1", NOW - timedelta(days=since_days)) == expected


def test_real_sessions(tmp_path):
    cfg = make_cfg(tmp_path)
    session(cfg, "a")
    session(cfg, "b", archived=True)
    (cfg.brain_root / "archive" / "inbox" / "b.2.jsonl").write_text("{}\n")
    (cfg.brain_root / "archive" / "inbox" / "c.3.jsonl").write_text("{}\n")
    assert F.real_sessions(cfg.brain_root) == {"a", "b", "c"}


@pytest.mark.parametrize("obs,expected", [
    # (weight, explicit, sessions, created 며칠 전) → (점수, 세션 수, 날 수)
    ([(2, False, ["s1"], 1), (2, False, ["s2"], 2), (2, False, ["s3"], 3)], (6, 3, 3)),
    ([(3, False, ["s1"], 1), (3, False, ["s1"], 1)], (3, 1, 1)),                 # 같은 세션 반복은 1건
    ([(1, True, ["s1"], 1), (2, False, ["s2"], 2)], (4, 2, 2)),                  # explicit 2배
    ([(3, False, [], 1), (3, False, ["s2"], 2)], (6, 1, 1)),                     # sessions 없음: 점수만
    ([(3, False, ["지어냄"], 1), (3, False, ["s2"], 2)], (6, 1, 1)),              # 없는 세션: 세지 않음
    ([(2, False, ["s1", "s2"], 1), (3, False, ["s2"], 2), (1, False, ["s3"], 2)], (4, 3, 2)),  # s1·s2 묶음 하나
    ([(9, False, ["s1"], 1), (True, False, ["s2"], 1)], (2, 2, 1)),              # 범위 밖 weight는 1
])
def test_observation_score_table(obs, expected):
    metas = [{"weight": w, "explicit": e, "sessions": s, "created": ago(d)} for w, e, s, d in obs]
    got = F.observation_score(metas, {"s1", "s2", "s3"})
    assert (got.score, len(got.sessions), len(got.days)) == expected


def test_activity_uses_latest_of_all(tmp_path):
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "base", "a", "lesson", age=200, modified_age=150)
    store = NoteStore(cfg.brain_root, RUN, NOW)
    store.scan()
    note = store.get(nid)
    empty = F.Usage()
    assert F.activity(note, empty, [], KST) == date.fromisoformat(ago(150))
    use(cfg, nid, "read", 100)
    u = F.read_usage(cfg.brain_root, KST)
    assert F.activity(note, u, [], KST) == date.fromisoformat(ago(100))
    exclude_line(cfg, nid, "archive", "archive", ts_ago(5))
    assert F.activity(note, u, F.exclusion_index(cfg)[nid], KST) == date.fromisoformat(ago(5))


def test_last_tier_move_and_sessions_at(tmp_path):
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "base", "a", "correction", sessions=["s1"])
    store = NoteStore(cfg.brain_root, "r1", NOW - timedelta(days=3))
    store.scan()
    store.move_tier(nid, "important")
    store2 = NoteStore(cfg.brain_root, "r2", NOW - timedelta(days=1))
    store2.scan()
    store2.move_tier(nid, "base")
    at, version = F.last_tier_move(cfg.brain_root, nid, KST)
    assert at == NOW - timedelta(days=1) and version.startswith(f"archive/versions/{nid}/r2-")
    assert F.sessions_at(cfg.brain_root, version) == {"s1"}
    assert F.last_tier_move(cfg.brain_root, "없음", KST) is None


def test_journal_last_date():
    body = "# p\n## 현재 상태\n- x\n## 일지\n### 2026-11-01\n- a\n### 2026-12-01\n- b\n### 이상한\n"
    assert F.journal_last_date(body) == date(2026, 12, 1)
    assert F.journal_last_date("") is None


def test_load_notes_skips_broken(tmp_path):
    cfg = make_cfg(tmp_path)
    nid = put(cfg, "base", "a", "lesson")
    (cfg.brain_root / "base" / "b.md").write_text("---\nid: x\nsummary: [\n---\n")
    store = NoteStore(cfg.brain_root, RUN, NOW)
    store.scan()
    assert set(F.load_notes(store)) == {nid}
