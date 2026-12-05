"""SessionStart 컨텍스트: sb-note 안내 + 장기기억 + 지금 프로젝트 작업 일지의 "현재 상태" (D24, D72, D81).
Claude Code의 additionalContext 상한(10,000자) 안인 9,500자에 맞춘다."""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

from sb.config import Config, brain_available
from sb.project import project_name

CONTEXT_LIMIT = 9500
TRUNCATED = "…(잘림)"

SB_GUIDE = """## Second Brain
- 결정 순간에 `sb-note <kind> "<한 줄>"`을 다른 명령과 묶지 말고 단독으로 실행한다. 출력이 "sb-note: 기록됨"일 때만 기록된 것이다.
  - decision: 사용자가 결정함 (무엇을, 왜)
  - rejection: 사용자가 추천을 거절함
  - reversal: 사용자가 앞 결정을 번복함
  - scope: 작업 범위를 넓히거나 좁힘
  - mark: 사용자가 어떤 노트를 "이거 중요해"라고 함. `--note <노트 id>` 필수
  - end: 사용자가 세션을 마무리하자고 하거나 끝났다고 함
- 지난 지식·결정·작업 일지가 필요하면 second-brain 스킬로 찾는다."""

OFF_LINE = "\n- 이 세션은 수집이 꺼져 있다. sb-note를 실행하지 않는다."


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def current_state(project_file: Path) -> Optional[str]:
    lines = _read_text(project_file).splitlines()
    try:
        start = next(i for i, l in enumerate(lines) if l.strip() == "## 현재 상태")
    except StopIteration:
        return None
    body: List[str] = []
    for line in lines[start + 1:]:
        if line.startswith("## "):
            break
        body.append(line)
    text = "\n".join(body).strip("\n")
    return text if text.strip() else None


def _read_optional(path: Path, label: str, warns: List[str], reader=None) -> Optional[str]:
    """label은 조사까지 붙여 받는다 (예: "장기기억을", "작업 일지를").
    UTF-8이 아닌 파일(UnicodeDecodeError)도 그 부분만 빼고 경고한다."""
    try:
        if not path.exists():
            return None
        return (reader or _read_text)(path)
    except (OSError, ValueError) as e:
        warns.append(f"Second Brain: {label} 읽지 못해 건너뜀 ({type(e).__name__})")
        return None


def _cap(lines: List[str], limit: int) -> Tuple[List[str], bool]:
    """limit자를 넘는 뒷줄은 어차피 들어갈 수 없으므로 미리 버린다 (아래 줄 단위 맞춤이 느려지지 않게)."""
    total = 0
    for i, line in enumerate(lines):
        total += len(line) + 1
        if total > limit:
            return lines[:i], True
    return lines, False


def _block(header: str, lines: List[str], cut: bool) -> str:
    return header + "\n".join(lines + ([TRUNCATED] if cut else []))


def build_context(cfg: Optional[Config], cwd: Optional[Path], collection_off: bool) -> Tuple[str, List[str]]:
    guide = SB_GUIDE + (OFF_LINE if collection_off else "")
    warns: List[str] = []
    if cfg is None:
        return guide, ["Second Brain: 설정 파일(~/.second-brain/config.json)이 없음"]
    if not brain_available(cfg):
        return guide, [f"Second Brain: 저장소({cfg.brain_root})가 없어 이 세션은 수집·사용 기록을 건너뜀"]

    index = _read_optional(cfg.brain_root / "important" / "index.md", "장기기억을", warns)
    index_lines = index.rstrip("\n").splitlines() if index and index.strip() else []

    state_lines: List[str] = []
    try:
        project = project_name(Path(cwd)) if cwd else None
    except OSError:  # 상위 폴더 권한 등으로 .git을 못 보면 작업 일지만 건너뛴다
        project = None
    if project:
        state = _read_optional(cfg.brain_root / "projects" / f"{project}.md", "작업 일지를", warns, current_state)
        state_lines = state.splitlines() if state else []

    index_header = "\n\n## 장기기억\n"
    state_header = f"\n\n## 작업 일지 현재 상태 ({project})\n"
    index_cut = state_cut = False

    def render() -> str:
        out = guide
        if index_lines:
            out += _block(index_header, index_lines, index_cut)
        if state_lines:
            out += _block(state_header, state_lines, state_cut)
        return out

    ctx = render()
    original = len(ctx)
    if original > CONTEXT_LIMIT:
        state_lines, state_cut = _cap(state_lines, CONTEXT_LIMIT)
        index_lines, index_cut = _cap(index_lines, CONTEXT_LIMIT)
        ctx = render()
    while len(ctx) > CONTEXT_LIMIT and state_lines:
        state_lines.pop()
        state_cut = True
        ctx = render()
    while len(ctx) > CONTEXT_LIMIT and index_lines:
        index_lines.pop()
        index_cut = True
        ctx = render()
    if original > CONTEXT_LIMIT:
        warns.append(f"Second Brain: 세션 컨텍스트가 {original}자라 {CONTEXT_LIMIT}자에 맞춰 줄임")
    return ctx, warns
