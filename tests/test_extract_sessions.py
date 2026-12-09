from __future__ import annotations

import os
from datetime import timedelta

import pytest

from extract_util import NOW, entry, make_cfg, write_inbox
from sb.extract.sessions import (Marks, archive_target, archived_paths, is_complete, list_sessions, read_marks,
                                 read_session, start_line, write_marks)
from sb.state import StateError


def test_reads_only_complete_lines(tmp_path):
    cfg = make_cfg(tmp_path)
    p = write_inbox(cfg, "s1", [entry("user", "a"), entry("assistant", "b")], tail='{"v": 1, "kind": "us')
    s = read_session(p)
    assert s.sid == "s1" and [l.n for l in s.lines] == [0, 1] and s.partial
    assert s.lines[1].entry["text"] == "b"


def test_broken_json_line_counted(tmp_path):
    cfg = make_cfg(tmp_path)
    p = write_inbox(cfg, "s1", [entry("user", "a")], tail="{깨짐\n[1, 2]\n")
    with open(p, "a", encoding="utf-8") as f:
        f.write('{"kind": "user", "text": "c"}\n')
    s = read_session(p)
    assert [l.entry is None for l in s.lines] == [False, True, True, False] and not s.partial
    assert [l.n for l in s.entries()] == [0, 3]


def test_empty_file(tmp_path):
    cfg = make_cfg(tmp_path)
    p = write_inbox(cfg, "s1", [])
    s = read_session(p)
    assert s.lines == [] and s.head is None and not s.partial


def test_head_changes_resets_start(tmp_path):
    cfg = make_cfg(tmp_path)
    p = write_inbox(cfg, "s1", [entry("user", "a"), entry("user", "b")])
    s = read_session(p)
    marks = Marks({"s1": {"line": 2, "head": s.head}})
    assert start_line(marks, s) == 2
    p.unlink()
    s2 = read_session(write_inbox(cfg, "s1", [entry("user", "새 파일", minute=5)]))
    assert start_line(marks, s2) == 0
    assert start_line(Marks({"s1": {"line": 99, "head": s2.head}}), s2) == 1  # 줄 수를 넘지 않음
    assert start_line(Marks(), s2) == 0


@pytest.mark.parametrize("entries,days_ago,expected", [
    ([{"kind": "note", "note_kind": "end"}], 0, True),
    ([{"kind": "user"}], 31, True),
    ([{"kind": "user"}], 29, False),
    ([{"kind": "note", "note_kind": "decision"}], 1, False),
])
def test_is_complete(tmp_path, entries, days_ago, expected):
    cfg = make_cfg(tmp_path)
    ts = (NOW - timedelta(days=days_ago)).isoformat(timespec="seconds")
    p = write_inbox(cfg, "s1", [entry(e["kind"], "x", ts=ts, **{k: v for k, v in e.items() if k != "kind"})
                                for e in entries])
    assert is_complete(read_session(p), NOW) is expected


def test_is_complete_falls_back_to_mtime(tmp_path):
    cfg = make_cfg(tmp_path)
    p = write_inbox(cfg, "s1", [entry("user", "x", ts="깨진 시각")])
    old = (NOW - timedelta(days=40)).timestamp()
    os.utime(p, (old, old))
    assert is_complete(read_session(p), NOW)


def test_marks_roundtrip_and_broken(tmp_path):
    cfg = make_cfg(tmp_path)
    assert read_marks(cfg) == Marks()
    write_marks(cfg, Marks({"s1": {"line": 3, "head": "h"}}, {"ops": []}, ["k"]))
    assert read_marks(cfg) == Marks({"s1": {"line": 3, "head": "h"}}, {"ops": []}, ["k"])
    (cfg.brain_root / "state" / "extract" / "marks.json").write_text("{깨짐", encoding="utf-8")
    with pytest.raises(StateError):
        read_marks(cfg)
    (cfg.brain_root / "state" / "extract" / "marks.json").write_text('{"sessions": []}', encoding="utf-8")
    with pytest.raises(StateError):
        read_marks(cfg)


def test_list_and_archived_paths(tmp_path):
    cfg = make_cfg(tmp_path)
    for name in ("b.jsonl", "a.jsonl", ".hidden.jsonl", "x y.jsonl", "c.txt"):
        (cfg.brain_root / "inbox" / name).write_text("", encoding="utf-8")
    assert [p.name for p in list_sessions(cfg.brain_root)] == ["a.jsonl", "b.jsonl"]
    folder = cfg.brain_root / "archive" / "inbox"
    folder.mkdir(parents=True)
    for name in ("s1.10.jsonl", "s1.jsonl", "s1.2.jsonl", "s10.jsonl"):
        (folder / name).write_text("", encoding="utf-8")
    assert [p.name for p in archived_paths(cfg.brain_root, "s1")] == ["s1.jsonl", "s1.2.jsonl", "s1.10.jsonl"]
    assert archive_target(cfg.brain_root, "s1").name == "s1.3.jsonl"
    assert archive_target(cfg.brain_root, "s2").name == "s2.jsonl"
