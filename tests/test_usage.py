from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from sb.config import Config
from sb.usage import read_note_id, record_read

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone(timedelta(hours=9)))


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "brain").mkdir()
    return Config("personal", "macbook-air", tmp_path / "brain", None)


def note(path, note_id="n-1"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nid: {note_id}\ntype: fact\n---\n본문\n", encoding="utf-8")
    return path


def usage_lines(cfg):
    p = cfg.brain_root / "usage" / "personal-macbook-air.jsonl"
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


def test_base_note_logged(cfg):
    assert record_read(cfg, note(cfg.brain_root / "base" / "a.md"), NOW) is True
    assert usage_lines(cfg) == [{"ts": "2026-12-05T10:00:00+09:00", "id": "n-1", "event": "read"}]


def test_important_and_projects_logged(cfg):
    assert record_read(cfg, note(cfg.brain_root / "important" / "b.md", "n-2"), NOW)
    assert record_read(cfg, note(cfg.brain_root / "projects" / "c.md", "p-1"), NOW)
    assert [e["id"] for e in usage_lines(cfg)] == ["n-2", "p-1"]


@pytest.mark.parametrize("rel", ["inbox/x.md", "archive/y.md", "state/z.md", "usage/u.md",
                                 "reports/r.md", ".obsidian/w.md"])
def test_excluded_dirs_ignored(cfg, rel):
    assert record_read(cfg, note(cfg.brain_root / rel), NOW) is False
    assert usage_lines(cfg) == []


def test_outside_brain_ignored(cfg, tmp_path):
    assert record_read(cfg, note(tmp_path / "other.md"), NOW) is False


def test_dotdot_path_outside_ignored(cfg, tmp_path):
    note(tmp_path / "other.md")
    assert record_read(cfg, cfg.brain_root / "base" / ".." / ".." / "other.md", NOW) is False


def test_non_md_ignored(cfg):
    p = cfg.brain_root / "base" / "a.txt"
    p.parent.mkdir(parents=True)
    p.write_text("---\nid: n-1\n---\n", encoding="utf-8")
    assert record_read(cfg, p, NOW) is False


def test_no_frontmatter_id_ignored(cfg):
    p = cfg.brain_root / "important" / "index.md"
    p.parent.mkdir(parents=True)
    p.write_text("# 장기기억\n", encoding="utf-8")
    assert record_read(cfg, p, NOW) is False


def test_quoted_id(tmp_path):
    p = tmp_path / "q.md"
    p.write_text("---\ntitle: x\nid: \"n-2\"\n---\n", encoding="utf-8")
    assert read_note_id(p) == "n-2"


def test_unclosed_frontmatter_none(tmp_path):
    p = tmp_path / "q.md"
    p.write_text("---\nid: n-2\n본문\n", encoding="utf-8")
    assert read_note_id(p) is None


def test_id_in_body_not_used(tmp_path):
    p = tmp_path / "q.md"
    p.write_text("---\ntitle: x\n---\nid: n-9\n", encoding="utf-8")
    assert read_note_id(p) is None


def test_missing_file_false(cfg):
    assert record_read(cfg, cfg.brain_root / "base" / "none.md", NOW) is False
