from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import pytest

from sb.frontmatter import parse
from sb.notes import NoteStore

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 7, 9, 30, tzinfo=KST)
RUN = "20261207T093000-mac-mini-seongmin"


def _w(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_scan(tmp_path):
    _w(tmp_path / "base" / "a.md", "---\nid: a\ntype: lesson\n---\n본문\n")
    _w(tmp_path / "important" / "b.md", "---\nid: b\n---\n")
    _w(tmp_path / "base" / "index.md", "# 단기기억\n")
    _w(tmp_path / "archive" / "versions" / "x" / "y.json", "{}")
    _w(tmp_path / "archive" / "versions" / "x" / "z.md", "---\nid: z\n---\n")
    _w(tmp_path / "archive" / "inbox" / "s.md", "---\nid: s\n---\n")
    _w(tmp_path / "archive" / "old.md", "---\nid: old\n---\n")
    _w(tmp_path / "base" / ".hidden" / "h.md", "---\nid: h\n---\n")
    _w(tmp_path / "topics" / "t.md", "---\nid: t\n---\n")
    store = NoteStore(tmp_path, RUN, NOW)
    ids = store.scan()
    assert set(ids) == {"a", "b", "old"} and store.problems == []
    n = store.get("a")
    assert n.path == tmp_path / "base" / "a.md" and n.meta["type"] == "lesson" and n.body == "본문\n"
    with pytest.raises(KeyError):
        store.get("zz")


def test_scan_problems(tmp_path):
    _w(tmp_path / "base" / "broken.md", "---\nsummary: a: b\n---\n")
    _w(tmp_path / "base" / "x1.md", "---\nid: dup\n---\n")
    _w(tmp_path / "important" / "x2.md", "---\nid: dup\n---\n")
    _w(tmp_path / "base" / "ok.md", "---\nid: ok\n---\n")
    store = NoteStore(tmp_path, RUN, NOW)
    ids = store.scan()
    assert set(ids) == {"dup", "ok"} and ids["dup"] == tmp_path / "base" / "x1.md"
    assert len(store.problems) == 2
    assert store.problems[0].startswith("base/broken.md: ") and store.problems[1].startswith("important/x2.md: ")


def test_names_excludes_versions(tmp_path):
    _w(tmp_path / "base" / "Alpha.md", "x")
    _w(tmp_path / "reports" / "2026-12-07.md", "x")
    _w(tmp_path / "archive" / "versions" / "n" / "Beta.md", "x")
    _w(tmp_path / ".obsidian" / "Gamma.md", "x")
    _w(tmp_path / "archive" / "Delta.md", "x")
    assert NoteStore(tmp_path, RUN, NOW).names() == {"alpha", "2026-12-07", "delta"}
