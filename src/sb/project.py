"""작업 폴더 → 프로젝트 이름 (D71). 파일 경로 projects/<이름>.md는 sb.notes.project_log_path가 정한다 (리뷰 6-4)."""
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
    if gitdir.parent.name == "worktrees":  # <공통 git 폴더>/worktrees/<이름>
        common = gitdir.parent.parent
        if common.name.startswith("."):  # <본 저장소>/.git, <본 저장소>/.bare
            return common.parent.name
        if common.name.endswith(".git"):  # 맨 저장소 <이름>.git
            return common.name[:-len(".git")]
        return common.name  # 이름에 .git이 없는 맨 저장소
    return workdir.name


def project_name(cwd: Path, home: Path = Path.home()) -> Optional[str]:
    cwd = Path(cwd)
    for d in [cwd, *cwd.parents]:
        if d == Path(home):  # 홈의 .git(dotfiles 등)은 프로젝트로 보지 않는다
            break
        git_path = d / ".git"
        if git_path.exists():
            name = _repo_name(git_path, d)
            return name.replace("/", "-") or None
    if cwd == Path(home) or cwd == Path(cwd.anchor) or not cwd.name:
        return None
    return cwd.name.replace("/", "-")
