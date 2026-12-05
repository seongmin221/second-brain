from __future__ import annotations

from sb.project import project_name


def test_git_repo_root_name(tmp_path):
    repo = tmp_path / "second-brain"
    (repo / ".git").mkdir(parents=True)
    (repo / "src" / "sb").mkdir(parents=True)
    assert project_name(repo / "src" / "sb", home=tmp_path / "home") == "second-brain"


def test_worktree_maps_to_main_repo(tmp_path):
    main = tmp_path / "second-brain"
    (main / ".git" / "worktrees" / "staff-x").mkdir(parents=True)
    wt = tmp_path / "wt" / "staff-x"
    wt.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {main}/.git/worktrees/staff-x\n", encoding="utf-8")
    assert project_name(wt, home=tmp_path / "home") == "second-brain"


def test_relative_gitdir(tmp_path):
    main = tmp_path / "proj"
    (main / ".git" / "worktrees" / "w").mkdir(parents=True)
    wt = tmp_path / "w"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: ../proj/.git/worktrees/w\n", encoding="utf-8")
    assert project_name(wt, home=tmp_path / "home") == "proj"


def test_non_git_uses_folder_name(tmp_path):
    d = tmp_path / "notes"
    d.mkdir()
    assert project_name(d, home=tmp_path / "home") == "notes"


def test_home_is_none(tmp_path):
    assert project_name(tmp_path, home=tmp_path) is None


def test_root_is_none(tmp_path):
    from pathlib import Path
    assert project_name(Path("/"), home=tmp_path) is None


def test_bare_repo_worktree_uses_repo_name(tmp_path):
    bare = tmp_path / "code" / "proj.git"
    (bare / "worktrees" / "w").mkdir(parents=True)
    wt = tmp_path / "w"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {bare}/worktrees/w\n", encoding="utf-8")
    assert project_name(wt, home=tmp_path / "home") == "proj"


def test_home_git_is_not_a_project(tmp_path):
    home = tmp_path / "home"
    (home / ".git").mkdir(parents=True)
    (home / "Desktop").mkdir()
    assert project_name(home, home=home) is None
    assert project_name(home / "Desktop", home=home) == "Desktop"
