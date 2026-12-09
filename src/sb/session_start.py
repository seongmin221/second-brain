"""SessionStart 컨텍스트: sb-note 안내 + 장기기억 + 지금 프로젝트 작업 일지의 "현재 상태" (D24, D72, D81, D83).
Claude Code의 additionalContext 상한(10,000자) 안인 9,500자에 맞춘다.

D83: 원본은 데몬 스레드에서 전체 READ_BUDGET초 안에 읽는다. 읽으면 로컬 사본(~/.second-brain/cache/<purpose>/)을
고쳐 쓰고, 못 읽으면(내려받지 않음·시간 초과·오류·저장소 없음) 사본을 "로컬 사본" 표시와 함께 넣는다.
원본 파일이 정상적으로 없으면 사본을 쓰지도 쓰지 않는다(새 brain과 읽기 실패를 구분).

D85 (D84를 바꿈): Claude Code가 띄운 프로세스는 dataless 파일 내려받기 정책이 꺼진 채 시작한다(EDEADLK).
sb는 시작할 때 자기 프로세스의 정책을 켜므로(fsio.allow_dataless_download), dataless 원본도 그냥 읽는다.
읽기가 내려받기를 기다리므로 READ_BUDGET 안에 못 끝나면 TIMEOUT으로 사본을 쓴다.
정책을 켜지 못해 EDEADLK가 나면 사본을 쓰고 한 번 경고한다."""
from __future__ import annotations

import errno
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from sb import config as _config
from sb.config import Config
from sb.fsio import atomic_write_text
from sb.notes import project_log_path
from sb.project import project_name

SB_HOME = _config.SB_HOME  # 테스트가 바꾼다
READ_BUDGET = 3.0
SF_DATALESS = 0x40000000  # <sys/stat.h>; 3.9 stat 모듈에는 없다
_stat = os.stat

OK, MISSING, DATALESS, ERROR, TIMEOUT, NO_BRAIN = "ok", "missing", "dataless", "error", "timeout", "no_brain"
_REASONS = {DATALESS: "내려받지 못함", TIMEOUT: "시간 초과"}

_workers: List[threading.Thread] = []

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
    return parse_current_state(_read_text(project_file))


def parse_current_state(text: str) -> Optional[str]:
    lines = text.splitlines()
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


def is_dataless(path: Path) -> bool:
    return bool(getattr(_stat(path), "st_flags", 0) & SF_DATALESS)


def read_sources(brain_root: Path, paths: List[Path], budget: float) -> Dict[Path, Tuple[str, object]]:
    """원본을 데몬 스레드에서 읽는다. 결과는 경로 → (상태, 글 또는 예외 이름).
    budget 안에 끝나지 않은 경로는 TIMEOUT이다. 멈춘 마운트에서는 stat도 막히므로 저장소 확인까지 스레드에서 한다."""
    results: Dict[Path, Tuple[str, object]] = {}

    def work() -> None:
        try:
            if not brain_root.is_dir():
                for p in paths:
                    results[p] = (NO_BRAIN, None)
                return
        except OSError as e:
            for p in paths:
                results[p] = (ERROR, type(e).__name__)
            return
        for p in paths:
            try:
                _stat(p)  # 없는 파일을 먼저 가린다. stat은 내려받기를 일으키지 않는다
                results[p] = (OK, _read_text(p))
            except FileNotFoundError:
                results[p] = (MISSING, None)
            except OSError as e:
                if e.errno == errno.EDEADLK:  # 내려받기 정책이 꺼져 있음 (D85)
                    results[p] = (DATALESS, None)
                else:
                    results[p] = (ERROR, type(e).__name__)
            except ValueError as e:
                results[p] = (ERROR, type(e).__name__)

    worker = threading.Thread(target=work, name="sb-read", daemon=True)
    _workers.append(worker)
    worker.start()
    worker.join(budget)
    return {p: results.get(p, (TIMEOUT, None)) for p in paths}


def call_within(fn: Callable[[], object], budget: float, name: str = "sb-check",
                on_late: Optional[Callable[[object], None]] = None) -> Tuple[bool, object]:
    """fn을 데몬 스레드에서 부르고 budget초만 기다린다. 끝났으면 (True, 결과), 아니면 (False, None).
    멈춘 마운트에서 is_dir 같은 stat도 막히므로 저장소 확인에 쓴다. fn이 낸 예외는 부른 쪽에서 다시 낸다.
    남은 스레드는 _workers에 올려, hook·sb roots가 출력 뒤 os._exit로 바로 끝나게 한다(reads_pending).

    결과는 꼭 한쪽만 받는다 (리뷰 5-3): 부른 쪽이 (True, 결과)를 받거나, 부른 쪽이 포기한 뒤 fn이 끝나면
    worker가 on_late(결과)를 부른다. 결과가 자원(lock 등)이면 on_late가 그것을 정리한다. 포기한 뒤 fn이 낸
    예외와 on_late의 예외는 버린다(받을 쪽이 없다). 부른 쪽이 기다리는 중에 예외(SystemExit 등)로 끝나도 포기로 본다."""
    box: Dict[str, object] = {}
    guard = threading.Lock()

    def work() -> None:
        try:
            value = fn()
        except BaseException as e:
            with guard:
                box["error"] = e
            return
        with guard:
            late = box.get("abandoned", False)
            if not late:
                box["value"] = value
                box["done"] = True
        if late and on_late is not None:
            try:
                on_late(value)
            except Exception:
                pass

    worker = threading.Thread(target=work, name=name, daemon=True)
    _workers.append(worker)
    worker.start()
    try:
        worker.join(budget)
    except BaseException:
        # 부른 쪽이 기다리다 끝남(launchd SIGTERM → SystemExit, Ctrl-C): 결과를 받을 쪽이 없으므로 포기로 본다.
        # worker가 이미 끝냈으면 그 결과를 여기서 on_late에 넘기고, 아직이면 worker가 끝난 뒤 넘긴다.
        with guard:
            box["abandoned"] = True
            finished_value = box.pop("value", None) if box.pop("done", False) else None
            has_value = finished_value is not None
        if has_value and on_late is not None:
            try:
                on_late(finished_value)
            except Exception:
                pass
        raise
    with guard:  # join이 끝난 뒤 worker가 막 끝냈을 수 있으므로, 포기 여부를 worker와 같은 자물쇠 안에서 정한다
        if "done" not in box and "error" not in box:
            box["abandoned"] = True
            return False, None
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return True, box.get("value")


def reads_pending() -> bool:
    """막힌 읽기 스레드가 남아 있으면 True. 그때 hook은 출력 뒤 os._exit(0)으로 바로 끝낸다."""
    return any(w.is_alive() for w in _workers)


def cache_dir(sb_home: Path, purpose: str) -> Path:
    return sb_home / "cache" / purpose


def _cache_paths(sb_home: Path, cfg: Config, project: Optional[str]) -> Dict[str, Path]:
    base = cache_dir(sb_home, cfg.purpose)
    out = {"index": base / "important-index.md"}
    log = project_log_path(base, project) if project else None  # 저장소와 같은 파일 이름 (리뷰 6-4)
    if log is not None:
        out["project"] = log
    return out


def _read_cache(path: Path) -> Optional[Tuple[str, str]]:
    """(글, "YYYY-MM-DD HH:MM") 또는 None."""
    try:
        text = path.read_text(encoding="utf-8")
        stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except (OSError, ValueError):
        return None
    return text, stamp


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


def build_context(cfg: Optional[Config], cwd: Optional[Path], collection_off: bool,
                  sb_home: Optional[Path] = None, budget: float = READ_BUDGET,
                  on_error: Optional[Callable[[Exception], None]] = None) -> Tuple[str, List[str]]:
    guide = SB_GUIDE + (OFF_LINE if collection_off else "")
    if cfg is None:
        return guide, ["Second Brain: 설정 파일(~/.second-brain/config.json)이 없음"]
    sb_home = Path(sb_home) if sb_home is not None else SB_HOME
    warns: List[str] = []

    try:
        project = project_name(Path(cwd)) if cwd else None
    except OSError:  # 상위 폴더 권한 등으로 .git을 못 보면 작업 일지만 건너뛴다
        project = None
    sources = {"index": cfg.brain_root / "important" / "index.md"}
    log = project_log_path(cfg.brain_root, project) if project else None  # NoteStore와 같은 함수 (리뷰 6-4)
    if log is not None:
        sources["project"] = log
    caches = _cache_paths(sb_home, cfg, project)
    results = read_sources(cfg.brain_root, list(sources.values()), budget)
    if any(status == NO_BRAIN for status, _ in results.values()):
        warns.append(f"Second Brain: 저장소({cfg.brain_root})가 없어 이 세션은 수집·사용 기록을 건너뜀")

    texts: Dict[str, Tuple[str, Optional[str]]] = {}  # key → (글, 사본 시각 또는 None)
    labels = {"index": "장기기억", "project": "작업 일지"}
    for key, src in sources.items():
        status, value = results[src]
        if status == OK:
            texts[key] = (str(value), None)
            try:
                atomic_write_text(caches[key], str(value))
            except Exception as e:  # 사본 쓰기 실패는 오류 로그만
                if on_error is not None:
                    on_error(e)
            continue
        if status == MISSING:
            continue
        reason = _REASONS.get(status, str(value)) if status != NO_BRAIN else "저장소 없음"
        cached = _read_cache(caches[key])
        if cached is None:
            if status != NO_BRAIN:
                warns.append(f"Second Brain: {labels[key]}{'을' if key == 'index' else '를'} 읽지 못해 건너뜀 ({reason})")
            continue
        texts[key] = cached
        warns.append(f"Second Brain: {labels[key]} 원본을 읽지 못해({reason}) 로컬 사본({cached[1]} 기준)을 넣음")
    if any(status == DATALESS for status, _ in results.values()):
        warns.append(download_blocked_warning(cfg.brain_root))

    def mark(stamp: Optional[str]) -> str:
        return f"(로컬 사본: {stamp} 기준. 원본을 읽지 못함)\n" if stamp else ""

    index_lines: List[str] = []
    index_stamp = None
    if "index" in texts and texts["index"][0].strip():
        index_lines = texts["index"][0].rstrip("\n").splitlines()
        index_stamp = texts["index"][1]
    state_lines: List[str] = []
    state_stamp = None
    if "project" in texts:
        state = parse_current_state(texts["project"][0])
        state_lines = state.splitlines() if state else []
        state_stamp = texts["project"][1]

    index_header = "\n\n## 장기기억\n" + mark(index_stamp)
    state_header = f"\n\n## 작업 일지 현재 상태 ({project})\n" + mark(state_stamp)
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



def download_blocked_warning(brain_root: Path) -> str:
    return (f"Second Brain: 원본을 이 기기에 내려받지 못함(EDEADLK). sb가 내려받기 정책을 켜지 못했을 수 있음: "
            f"{brain_root}")


def refresh_longterm_cache(cfg: Config, sb_home: Path, budget: float = READ_BUDGET) -> List[str]:
    """설치 끝에 장기기억 원본을 한 번 읽어 사본을 만든다 (D83 §4). 한 일·경고를 한 줄씩 돌려준다.
    설치를 실패시키지 않는다."""
    index = cfg.brain_root / "important" / "index.md"
    cache = cache_dir(Path(sb_home), cfg.purpose) / "important-index.md"
    status, value = read_sources(cfg.brain_root, [index], budget)[index]
    if status == OK:
        try:
            atomic_write_text(cache, str(value))
        except OSError as e:
            return [f"장기기억 사본을 쓰지 못함 ({type(e).__name__}): {cache}"]
        return [f"장기기억 사본 만듦: {cache}"]
    if status == DATALESS:
        return ["경고: " + download_blocked_warning(cfg.brain_root)]
    if status == TIMEOUT:
        return [f"장기기억 원본을 {budget:g}초 안에 읽지 못해 사본을 만들지 않음"]
    if status == MISSING:
        return []
    return [f"장기기억 원본을 읽지 못해 사본을 만들지 않음 ({value or status})"]
