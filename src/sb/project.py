"""작업 폴더 → 프로젝트 이름 (D71). 2단계 추출도 이 함수로 projects/<이름>.md를 정한다."""
from __future__ import annotations

from pathlib import Path
from typing import Optional


def _repo_name(git_path: Path, workdir: Path) -> str:
    if git_path.is_dir():
        return workdir.name
    try:
        first = git_path.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError):
        return workdir.name
    if not first.startswith("gitdir:"):
        return workdir.name
    gitdir = Path(first[len("gitdir:"):].strip())
    if not gitdir.is_absolute():
        gitdir = (workdir / gitdir).resolve()
    if gitdir.parent.name == "worktrees":  # <본 저장소>/.git/worktrees/<이름>
        return gitdir.parent.parent.parent.name
    return workdir.name


def project_name(cwd: Path, home: Path = Path.home()) -> Optional[str]:
    cwd = Path(cwd)
    for d in [cwd, *cwd.parents]:
        git_path = d / ".git"
        if git_path.exists():
            name = _repo_name(git_path, d)
            return name.replace("/", "-") or None
    if cwd == Path(home) or cwd == Path(cwd.anchor) or not cwd.name:
        return None
    return cwd.name.replace("/", "-")
