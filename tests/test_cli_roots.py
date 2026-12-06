from __future__ import annotations

from pathlib import Path

from conftest import write_cfg
from sb.cli import main

REPO = Path(__file__).resolve().parent.parent


def test_roots_lists_existing(tmp_path, capsys, monkeypatch):
    brain = tmp_path / "brain"
    (brain / "base").mkdir(parents=True)
    (brain / "projects").mkdir()
    (brain / "inbox").mkdir()
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path)))
    assert main(["roots"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"# brain: {brain} (personal)", str(brain / "base"), str(brain / "projects")]


def test_roots_no_config(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("SB_CONFIG", str(tmp_path / "none.json"))
    assert main(["roots"]) == 1
    assert "설정 파일이 없음" in capsys.readouterr().err


def test_roots_brain_missing(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path)))
    assert main(["roots"]) == 1
    assert "저장소가 없음" in capsys.readouterr().err


def test_skill_frontmatter():
    text = (REPO / "skill" / "second-brain" / "SKILL.md").read_text(encoding="utf-8")
    head = text.split("---")[1]
    assert "name: second-brain" in head and "description:" in head
    for rule in ("sb roots", "rg -i -l", "base/index.md", "Read 도구", "sb-note mark"):
        assert rule in text
