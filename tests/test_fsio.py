from __future__ import annotations

import json

from sb.fsio import append_jsonl, atomic_write_text


def test_append_creates_parent_and_lines(tmp_path):
    p = tmp_path / "a" / "b.jsonl"
    append_jsonl(p, {"t": "한글"})
    append_jsonl(p, {"t": 2})
    lines = p.read_text(encoding="utf-8").splitlines()
    assert [json.loads(l) for l in lines] == [{"t": "한글"}, {"t": 2}]
    assert "한글" in lines[0]


def test_atomic_write_replaces(tmp_path):
    p = tmp_path / "x" / "f.txt"
    atomic_write_text(p, "a")
    atomic_write_text(p, "b")
    assert p.read_text(encoding="utf-8") == "b"
    assert [x.name for x in p.parent.iterdir()] == ["f.txt"]


def test_atomic_write_keeps_symlink_and_mode(tmp_path):
    import os
    target = tmp_path / "dotfiles" / "settings.json"
    target.parent.mkdir()
    target.write_text("old", encoding="utf-8")
    os.chmod(target, 0o644)
    link = tmp_path / "settings.json"
    link.symlink_to(target)
    atomic_write_text(link, "new")
    assert link.is_symlink() and target.read_text(encoding="utf-8") == "new"
    assert (os.stat(target).st_mode & 0o777) == 0o644


def test_fsio_move(tmp_path):
    import pytest

    from sb.fsio import move
    src = tmp_path / "a.md"
    src.write_text("x")
    dst = tmp_path / "sub" / "b.md"
    move(src, dst)
    assert dst.read_text() == "x" and not src.exists()
    src.write_text("y")
    with pytest.raises(FileExistsError):
        move(src, dst)
    assert src.read_text() == "y" and dst.read_text() == "x"
