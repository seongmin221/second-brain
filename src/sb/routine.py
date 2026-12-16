"""중앙 루틴 뼈대 (설계 "중앙 루틴 단계" 1–12, D86).

launchd LaunchAgent로 돌고 Stop hook이 깨운다. 사전 점검(1)을 지나면 lock을 잡고 STEPS를 차례로 부른 뒤,
보고 노트(11)를 쓰고 메신저로 보낸다(12). 각 단계는 "모듈:함수"로 가리키는 step(ctx) -> StepResult다.
2a·2b·2c는 자기 패키지의 stub만 채운다.
"""
from __future__ import annotations

import importlib
import os
import subprocess
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from sb import __version__, drive, fetch, llm, waits
from sb.conflicts import COPY, looks_like_copy
from sb.frontmatter import FrontmatterError, parse
from sb.config import SB_HOME, Config
from sb.lock import ROUTINE_TTL, Lock, LockBusy, acquire
from sb.messenger import (Messenger, MessengerError, NullMessenger, Question, get_messenger, mark_asked,
                          open_questions, question_asked, question_ref, record_question, set_question_ref)
from sb.notes import NoteStore
from sb.report import Report
from sb.session_start import call_within
from sb.state import (LastRun, StateError, local_get, local_set, new_run_id, newer_than_me, once_per_day,
                      ran_today, read_json, read_last_run, state_dir, write_json, write_last_run)

FETCH_BUDGET = 300
LINT_EVERY_DAYS = 7
IO_BUDGET = 10.0  # 저장소 I/O 한 번(last-run·lock·보고). 멈춘 마운트에서 루틴이 영원히 붙잡히지 않게
SCAN_BUDGET = 120.0  # 노트 전체 읽기
FETCH_DIRS = ("base", "important", "projects", "inbox", "state", "reports")
CONFLICT_DIRS = FETCH_DIRS

# "다음 깨우기에 다시 본다"로 끝나는 상태 (리뷰 4-A). 모두 retry()를 거쳐 sb.waits로 이어진 시간을 재고,
# 기한(waits.DEADLINE, 잠자기 틈 제외)을 넘기면 하루 한 번 알린다. 끝나는 조건은 그 상태가 풀리는 것이다.
# 루틴이 다시 볼 상태가 아닌 결과(ran·failed·done-today 등)로 끝나면 기다림 기록을 모두 지운다.
RETRY_STATUSES = ("no-access", "busy")
WAITS: dict = {
    "last-run": ("저장소의 last-run을 읽지 못함", "클라우드 드라이브가 멈췄는지 확인하세요"),
    "access": ("드라이브 업로드를 확인하지 못함", "iCloud 동기화와 brain 경로(클라우드 드라이브 안인지)를 확인하세요"),
    "lock": ("저장소의 lock을 잡지 못함", "클라우드 드라이브가 멈췄는지 확인하세요"),
    "busy": ("다른 실행이 lock을 쥐고 있음", "sb routine status로 lock을 쥔 쪽을 확인하세요"),
    "fetch": ("저장소 파일을 다 내려받지 못함", "Finder에서 저장소 파일이 내려받아지는지 확인하세요"),
    "storage": ("저장소가 응답하지 않음", "클라우드 드라이브가 멈췄는지 확인하세요"),
}


def _wait_key(key: str) -> str:
    return f"routine-{key}"


STEPS: Tuple[Tuple[str, str], ...] = (
    ("conflicts", "sb.routine:check_conflicts"),
    ("catch_up", "sb.bot:catch_up"),
    ("extract", "sb.extract:extract"),
    ("sessions", "sb.extract:close_sessions"),
    ("patterns", "sb.curate:update_patterns"),
    ("usage_archive", "sb.curate:usage_and_archive"),
    ("promote", "sb.curate:promote"),
    ("indexes", "sb.curate:rebuild_indexes"),
    ("lint", "sb.curate:lint"),
)


@dataclass
class StepResult:
    status: str  # "ok" | "skipped"
    message: str = ""
    counts: dict = field(default_factory=dict)


@dataclass
class RunContext:
    cfg: Config
    now: datetime
    today: str
    run_id: str
    store: NoteStore
    report: Report
    lock: Lock
    messenger: Messenger
    llm: Callable[..., "llm.LlmResult"]
    log: Callable[[str], None]
    questions: List[Question] = field(default_factory=list)


@dataclass
class RunOutcome:
    status: str  # "ran" | "done-today" | "old-version" | "failed-today" | "no-access" | "busy" | "failed"
    reason: str


class StorageTimeout(TimeoutError):
    """저장소 I/O가 시간 안에 끝나지 않음 (멈춘 마운트). 남은 스레드는 cli가 os._exit로 버린다 (reads_pending)."""


def _within(fn: Callable[[], object], what: str, budget: Optional[float] = None,
            on_late: Optional[Callable[[object], None]] = None) -> object:
    """저장소 I/O를 시간 제한 안에서 한다. fn의 예외는 그대로, 시간이 지나면 StorageTimeout.
    fn이 자원을 돌려주면 on_late로 포기한 뒤 늦게 생긴 자원을 정리한다 (리뷰 5-3)."""
    budget = IO_BUDGET if budget is None else budget
    finished, value = call_within(fn, budget, name="sb-routine-io", on_late=on_late)
    if not finished:
        raise StorageTimeout(f"{what}: {budget:g}초 안에 끝나지 않음 (클라우드 드라이브가 멈췄을 수 있음)")
    return value


def resolve(target: str) -> Callable[[RunContext], StepResult]:
    module, _, name = target.partition(":")
    return getattr(importlib.import_module(module), name)


def _now() -> datetime:
    return datetime.now().astimezone()


def make_logger(log_dir: Path, today: str, run_id: str) -> Callable[[str], None]:
    path = Path(log_dir) / f"routine-{today}.log"

    def log(msg: str) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                for line in str(msg).splitlines() or [""]:
                    f.write(f"{_now().isoformat(timespec='seconds')} {run_id} {line}\n")
        except OSError:
            pass
    return log


# ---- 2: 충돌 사본 점검 (D14, D61) ----

def _idless(path: Path) -> bool:
    """frontmatter를 읽었고 id가 없는 .md인가. 읽지 못하면 노트일 수 있으므로 False (판정은 judge가 "의심")."""
    try:
        meta, _ = parse(path.read_text(encoding="utf-8"))
    except (FrontmatterError, OSError, UnicodeDecodeError):
        return False
    return meta.get("id") in (None, "")


def find_conflicts(brain_root: Path, store: Optional[NoteStore] = None) -> List[Tuple[str, str]]:
    """CONFLICT_DIRS 아래의 충돌 사본과 의심. (상대 경로, "사본" 또는 "의심") 목록 (리뷰 6-2·3).
    - 노트 파일(id가 있거나 frontmatter를 읽지 못한 .md): NoteStore.scan의 판정(sb.conflicts.judge)을 그대로 쓴다.
      사본 모양 이름이면 늘 남긴다. id가 겹치면 "사본", id가 다르거나 알 수 없으면 "의심"이다.
    - 노트가 아닌 파일(inbox·state·reports 등, 그리고 노트 폴더의 id 없는 .md — 루틴이 만드는 index.md 같은 목록
      파일): 견줄 id가 없으므로 이름 모양이면 "사본"이다 (carryover nit 3)."""
    if store is None:
        store = NoteStore(brain_root, "conflicts", datetime.now())
    store._ensure_scanned()  # 읽지 않은 store로 노트를 노트가 아닌 파일처럼 보지 않는다
    with_id = set(store.ids.values()) | set(store.conflict_copies)
    with_id |= {p for paths in store.duplicates.values() for p in paths}
    note_files = {p for p in store.files if p in with_id or not _idless(p)}
    found: List[Tuple[str, str]] = []
    for top in CONFLICT_DIRS:
        base = Path(brain_root) / top
        if not base.is_dir():
            continue
        for dirpath, dirnames, files in os.walk(str(base)):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            names = set(files)
            for name in sorted(files):
                path = Path(dirpath) / name
                rel = path.relative_to(brain_root).as_posix()
                if path in note_files:
                    kind = store.copy_kinds.get(path)
                    if kind is not None:
                        found.append((rel, "사본" if kind == COPY else "의심"))
                elif looks_like_copy(name, names):
                    found.append((rel, "사본"))
    return found


def check_conflicts(ctx: RunContext) -> StepResult:
    """iCloud(`a 2.md`)·WORKS(`Conflict_…`) 충돌 사본과 의심을 찾아 알리기만 한다. 고치거나 지우지 않는다."""
    found = _within(lambda: find_conflicts(ctx.cfg.brain_root, ctx.store), "충돌 사본 찾기", SCAN_BUDGET)
    copies = [rel for rel, kind in found if kind == "사본"]  # type: ignore[union-attr]
    suspects = [rel for rel, kind in found if kind == "의심"]  # type: ignore[union-attr]
    for rel in copies:
        ctx.log(f"충돌 사본: {rel}")
    for rel in suspects:
        ctx.log(f"충돌 사본 의심: {rel}")
    if not found:
        return StepResult("ok", "충돌 사본 없음", {"conflicts": 0})
    parts = [f"{label} {len(rels)}개: {', '.join(rels[:5])}" + (" …" if len(rels) > 5 else "")
             for label, rels in (("충돌 사본", copies), ("충돌 사본 의심", suspects)) if rels]
    message = "; ".join(parts)
    ctx.report.note(message)
    return StepResult("ok", message, {"conflicts": len(copies), "suspects": len(suspects)})


# ---- 실행 ----

def _inbox_bytes(brain_root: Path) -> int:
    total = 0
    for dirpath, _, files in os.walk(str(Path(brain_root) / "inbox")):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def _lint_due(cfg: Config, today: str) -> Tuple[bool, str]:
    try:
        data = read_json(state_dir(cfg) / "last-lint.json")
    except StateError:
        return True, "last-lint 깨짐"
    if not data or not data.get("date"):
        return True, "last-lint 없음"
    try:
        days = (date.fromisoformat(today) - date.fromisoformat(str(data["date"]))).days
    except ValueError:
        return True, "last-lint 날짜 해석 실패"
    return days >= LINT_EVERY_DAYS, f"{days}일 전"


class _Failed(Exception):
    def __init__(self, step: str, reason: str, stuck: bool = False):
        super().__init__(f"{step}: {reason}")
        self.step = step
        self.reason = reason
        self.stuck = stuck  # 저장소가 응답하지 않아 실패함: 끝내기에서 저장소에 더 쓰지 않는다


class _Io:
    """끝내기의 저장소 I/O. 한 번 시간이 지나면 그 뒤로는 저장소(와 메신저)에 손대지 않고 로컬 로그만 남긴다."""

    def __init__(self, log: Callable[[str], None], ok: bool = True):
        self.log = log
        self.ok = ok
        if not ok:
            log("저장소가 응답하지 않아 남은 저장소 쓰기를 건너뜀")

    def __call__(self, fn: Callable[[], object], what: str, default: object = None) -> object:
        if not self.ok:
            return default
        try:
            return _within(fn, what)
        except StorageTimeout as e:
            self.ok = False
            self.log(f"저장소가 응답하지 않아 남은 저장소 쓰기를 건너뜀: {e}")
            return default


def run(cfg: Config, now: datetime, *, force: bool = False, steps=STEPS, access=drive.check_access,
        ping=llm.ping, messenger: Optional[Messenger] = None, sb_home: Path = SB_HOME,
        fetch_tree=fetch.fetch_tree, sleep=time.sleep, clock: Callable[[], datetime] = _now) -> RunOutcome:
    """force는 사전 점검 1·3(오늘 끝남·오늘 실패)을 건너뛴다(수동 재실행용)."""
    today = now.date().isoformat()
    run_id = new_run_id(cfg, now)
    log_dir = Path(sb_home) / "logs"
    log = make_logger(log_dir, today, run_id)
    log(f"시작: sb {__version__}, {cfg.purpose}/{cfg.device}, force={force}")

    if messenger is None:
        try:
            messenger = get_messenger(cfg, log_dir)
        except Exception as e:  # 조용히 대체하지 않는다: 로그에 WARN으로 남긴다 (리뷰 2-6)
            log(f"WARN 메신저를 만들지 못함, 보고·알림은 messenger.log에만 남음: {type(e).__name__}: {e}")
            messenger = NullMessenger(log_dir)

    def notify(text: str, thread: Optional[str] = None) -> Optional[str]:
        try:
            return messenger.send_text(text, thread=thread) or None  # NullMessenger의 ""는 ref가 아니다 (리뷰 1-8)
        except (MessengerError, OSError) as e:
            log(f"메신저 오류(무시): {type(e).__name__}: {e}")
            return None

    def outcome(status: str, reason: str) -> RunOutcome:
        """다시 볼 상태가 아닌 결과. 이어지던 기다림이 끝났으므로 기록을 지운다."""
        if status in RETRY_STATUSES:
            raise ValueError(f"{status}는 retry()로 끝내야 함")  # 기한 없는 다시 보기를 막는다
        try:
            waits.clear(cfg, [_wait_key(k) for k in WAITS], sb_home=sb_home)
        except OSError as e:
            log(f"기다림 기록을 지우지 못함: {e}")
        log(f"결과: {status} ({reason})")
        return RunOutcome(status, reason)

    def first_today(key: str) -> bool:
        """once_per_day. 표시를 쓰지 못하면 매번 알리게 되므로 알리지 않고 로그에 남긴다(doctor도 보여 줌)."""
        try:
            return once_per_day(cfg, key, today, sb_home)
        except OSError as e:
            log(f"알림 표시({key})를 쓰지 못해 알리지 않음: {type(e).__name__}: {e}")
            return False

    def retry(key: str, reason: str, status: str = "no-access") -> RunOutcome:
        """다음 깨우기에 다시 보는 결과로 끝내는 유일한 길 (리뷰 4-A). 로컬 failed를 남기지 않는다.
        이어진 시간이 기한을 넘기면 하루 한 번 알린다."""
        what, hint = WAITS[key]
        try:
            w: Optional[waits.Wait] = waits.observe(cfg, _wait_key(key), now, reason, sb_home=sb_home)
        except OSError as e:  # 기한을 잴 수 없으면 조용히 다시 보기만 하게 된다. 그래서 따로 알린다 (리뷰 6-6)
            log(f"기다림 기록을 쓰지 못함: {e}")
            w = None
            if first_today("wait-record"):
                notify(f"Second Brain: 이 기기({cfg.device})에서 '{what}' 상태로 다시 보는 중인데, 로컬 기록을 쓰지"
                       f" 못해 얼마나 이어졌는지 잴 수 없음 ({type(e).__name__}: {e})."
                       f" ~/.second-brain/state 권한과 디스크 공간을 확인하세요")
        if w is not None:
            log(f"다시 봄: {key} {w.waited / 3600:.1f}시간째")
            if w.overdue and first_today(f"wait-{key}"):
                notify(f"Second Brain: 이 기기({cfg.device})에서 '{what}' 상태가 {w.waited / 3600:.1f}시간째"
                       f" 이어져 정리를 하지 못함 ({reason}). {hint}")
        log(f"결과: {status} ({reason})")
        return RunOutcome(status, reason)

    def last_run() -> Optional[LastRun]:
        return _within(lambda: read_last_run(cfg), "last-run 읽기")  # type: ignore[return-value]

    def release(lock: Lock) -> None:
        try:
            _within(lock.release, "lock 풀기")
        except Exception as e:
            log(f"lock을 풀지 못함 (만료되면 다음 실행이 넘겨받음): {type(e).__name__}: {e}")
        finally:
            lock.release_local()  # 저장소가 멈춰 위 풀기가 끝나지 않아도 같은 기기 flock은 푼다

    # 1–3: last-run과 로컬 표시
    try:
        lr = last_run()
    except StateError as e:
        log(f"last-run이 깨짐, 없는 것으로 봄: {e}")
        lr = None
    except (TimeoutError, OSError) as e:
        return retry("last-run", f"last-run을 읽지 못함 ({e})")
    if not force and ran_today(lr, today):
        local_set(cfg, "done", today, sb_home)
        return outcome("done-today", f"{lr.device}에서 오늘 끝남")  # type: ignore[union-attr]
    if newer_than_me(lr):
        if first_today("old-version"):
            notify(f"Second Brain: 이 기기의 sb({__version__})가 {lr.device}의 sb({lr.sb_version})보다 오래돼"  # type: ignore[union-attr]
                   " 추출하지 않음. scripts/install-app.sh로 갱신하세요")
        local_set(cfg, "old-version", f"{today} {__version__}", sb_home)  # 이 버전으로는 오늘 깨우지 않음 (리뷰 3-10)
        return outcome("old-version", f"{lr.device}의 sb {lr.sb_version}")  # type: ignore[union-attr]
    if not force and local_get(cfg, "failed", sb_home) == today:
        return outcome("failed-today", "이 기기는 오늘 이미 실패함 (sb routine run --force로 다시)")

    # 4: 드라이브 접근 (대기 0초)
    acc = access(cfg, now, sb_home)
    log(f"접근 판정: {acc.state} ({acc.reason})")
    if not acc.ok:
        return retry("access", acc.reason)

    # 5: lock
    try:
        lock = _within(lambda: acquire(cfg, "routine", ROUTINE_TTL, now, sleep=sleep, sb_home=sb_home), "lock 잡기",
                       on_late=lambda late: late.release())  # 포기한 뒤 잡힌 lock은 worker가 바로 푼다
    except LockBusy as e:
        return retry("busy", str(e), status="busy")
    except (TimeoutError, OSError) as e:  # 저장소가 멈춤: 그날 실패로 두지 않고 다음 깨우기에 다시 본다
        return retry("lock", f"lock을 잡지 못함 ({e})")
    if lock.took_over:
        log(f"만료된 lock을 넘겨받음: {lock.took_over}")

    report: Optional[Report] = None
    ctx: Optional[RunContext] = None
    failed: Optional[_Failed] = None
    try:
        # 6: lock을 잡은 뒤 다시 본다 (다른 프로세스가 그사이 끝냈을 수 있다)
        try:
            lr = last_run()
        except StateError:
            lr = None
        except (TimeoutError, OSError) as e:  # 첫 읽기와 같다: 저장소가 멈춤 → lock을 풀고 다음 깨우기에 다시 본다
            release(lock)
            return retry("last-run", f"lock을 잡은 뒤 last-run을 읽지 못함 ({e})")
        if not force and ran_today(lr, today):
            local_set(cfg, "done", today, sb_home)
            release(lock)
            return outcome("done-today", "lock을 잡은 뒤 보니 오늘 끝남")

        report = _within(lambda: Report(cfg, today, cfg.device, run_id), "보고 JSON 읽기")  # type: ignore[assignment]

        # 7: 내려받기 (D85)
        roots = _within(lambda: [cfg.brain_root / d for d in FETCH_DIRS if (cfg.brain_root / d).is_dir()],
                        "저장소 폴더 확인")
        # 내려받기 실패·시간 초과·OSError는 저장소가 아직 준비되지 않은 것으로 본다(매니저 결정, 리뷰 3-7).
        # no-access처럼 lock만 풀고 끝낸다: 보고·last-run·로컬 failed·알림 없이 다음 깨우기에 다시 본다.
        # 시간 초과 때 남은 내려받기 스레드는 읽기만 하고, 여기서는 저장소에 lock 풀기 말고는 쓰지 않는다.
        try:
            fetched, fetch_failed, finished = fetch_tree(roots, FETCH_BUDGET, suffix=(".md", ".jsonl", ".json"))
        except OSError as e:
            fetched, fetch_failed, finished, why = 0, 0, False, f"내려받기 오류 ({type(e).__name__}: {e})"
        else:
            why = (f"내려받기 실패 {fetch_failed}개" if finished
                   else f"내려받기 시간 초과 ({FETCH_BUDGET}초 안에 다 내려받지 못함)")
        log(f"내려받기: {fetched}개, 실패 {fetch_failed}개, {'끝남' if finished else '시간 초과'}")
        if fetch_failed or not finished:
            release(lock)
            return retry("fetch", f"{why}, 다음 깨우기에 다시 봄")

        # 8: claude 인증과 Read (D32 대신)
        try:
            pong = ping(cfg.brain_root, log=log)
            log(f"ping: ok ({pong.num_turns} turns)")
        except llm.LlmError as e:
            raise _Failed("ping", str(e)) from e

        store = NoteStore(cfg.brain_root, run_id, now)
        _within(store.scan, "노트 읽기", SCAN_BUDGET)
        log(f"노트 {len(store.ids)}개, 문제 {len(store.problems)}개")
        for p in store.problems:
            log(f"노트 문제: {p}")

        def llm_call(prompt: str, schema: dict, *, model: str = llm.DEFAULT_MODEL,
                     max_turns: int = llm.DEFAULT_MAX_TURNS, timeout: float = llm.DEFAULT_TIMEOUT) -> "llm.LlmResult":
            """단계가 정하는 것은 model·max_turns·timeout뿐이다. brain_root·log·run은 루틴이 정한다 (리뷰 4-7)."""
            _within(lambda: lock.refresh(clock()), "lock 갱신")
            return llm.run_json(prompt, schema, brain_root=cfg.brain_root, model=model, max_turns=max_turns,
                                timeout=timeout, log=log)

        ctx = RunContext(cfg, now, today, run_id, store, report, lock, messenger, llm_call, log)

        for name, target in steps:
            try:
                if name == "lint":
                    due, why = _within(lambda: _lint_due(cfg, today), "last-lint 읽기")  # type: ignore[misc]
                    if not due:
                        log(f"단계 {name}: 건너뜀 (lint {why})")
                        continue
                _within(lambda: lock.refresh(clock()), "lock 갱신")
                result = resolve(target)(ctx)
                if name == "lint" and result.status == "ok":  # 쓰기 실패도 lint 실패다 (리뷰 1-9). skipped면 안 씀 (2-7)
                    _within(lambda: write_json(state_dir(cfg) / "last-lint.json", {"v": 1, "date": today}),
                            "last-lint 쓰기")
            except Exception as e:  # LockLost 포함
                raise _Failed(name, f"{type(e).__name__}: {e}", isinstance(e, StorageTimeout)) from e
            log(f"단계 {name}: {result.status} {result.message}".rstrip())
    except _Failed as e:
        failed = e
    except Exception as e:  # 준비 중 예외(보고 JSON 깨짐, 드라이브 오류 등)
        failed = _Failed("prepare", f"{type(e).__name__}: {e}", isinstance(e, StorageTimeout))
    storage_ok: Optional[bool] = None
    try:
        if failed is not None:
            log(f"실패: {failed.step} ({failed.reason})")
        storage_ok = _finish(cfg, now, today, run_id, lock, report, ctx, messenger, failed, sb_home, log, notify)
    finally:
        if storage_ok is False:  # 멈춘 저장소에 또 붙잡히지 않는다. lock은 만료되면 다음 실행이 넘겨받는다
            log("저장소가 응답하지 않아 lock을 풀지 않음 (만료되면 다음 실행이 넘겨받음)")
            lock.release_local()
        else:
            release(lock)
    # 결과는 일이 어떻게 됐는지로 정한다. 기록을 남겼는지로 정하지 않는다 (리뷰 5-5).
    # - 진짜 실패: 끝내기에서 저장소가 멈춰도 failed(종료 코드 1)다.
    # - 저장소 멈춤 때문에 실패했거나, 일은 끝났는데 기록을 못 남김: 다시 볼 상태(storage).
    reason = f"{failed.step}: {failed.reason}" if failed is not None else ""
    if failed is not None and not failed.stuck:
        return outcome("failed", reason + ("" if storage_ok else " (저장소가 응답하지 않아 보고·last-run을 남기지 못함)"))
    if not storage_ok:
        return retry("storage", (reason + " " if reason else "") + "(저장소가 응답하지 않아 기록을 남기지 못함)")
    return outcome("ran", "끝남")


def _finish(cfg: Config, now: datetime, today: str, run_id: str, lock: Lock, report: Optional[Report],
            ctx: Optional[RunContext], messenger: Messenger, failed: Optional[_Failed], sb_home: Path,
            log: Callable[[str], None], notify: Callable[..., Optional[str]]) -> bool:
    """끝(성공·실패 공통): 보고 노트 → 보내기 → 실패 알림 → last-run → 로컬 표시. 하나가 실패해도 다음을 한다.
    저장소 I/O는 시간 제한 안에서 하고, 한 번 시간이 지나면 저장소·보고 보내기에 더 손대지 않고 로컬 로그만 남긴다.
    저장소가 끝까지 응답했으면 True.
    진짜 실패(저장소 멈춤이 아닌 단계 실패)는 저장소가 멈춰도 숨기지 않는다 (리뷰 5-5): 실패 알림(글만, 저장소를
    쓰지 않음)을 보내고 로컬 failed를 남긴다. 저장소 멈춤 때문에 실패한 실행은 로컬 표시 없이 다음 깨우기에 다시 본다."""
    io = _Io(log, ok=not (failed is not None and failed.stuck))
    if report is None and failed is not None:
        try:
            report = io(lambda: Report(cfg, today, cfg.device, run_id), "보고 JSON 읽기")  # type: ignore[assignment]
        except Exception as e:
            log(f"보고를 만들지 못함: {type(e).__name__}: {e}")
    if report is not None and failed is not None:
        report.fail(failed.step, failed.reason)

    # 11: 보고 노트
    path: Optional[Path] = None
    if report is not None and not report.is_empty():
        try:
            path = io(report.write, "보고 노트 쓰기")  # type: ignore[assignment]
            if path is not None:
                log(f"보고 노트: {path.relative_to(cfg.brain_root).as_posix()}")
        except Exception as e:
            log(f"보고 노트를 쓰지 못함: {type(e).__name__}: {e}")

    # 12: 보내기
    ref: Optional[str] = None
    if report is not None and path is not None and io.ok:
        # 수집함 크기는 덤이다: 시간이 지나도 io.ok를 바꾸지 않고 "알 수 없음"으로 둔다 (리뷰 2-2)
        try:
            finished, inbox_bytes = call_within(lambda: _inbox_bytes(cfg.brain_root), IO_BUDGET, name="sb-inbox-size")
        except Exception:
            finished, inbox_bytes = False, None
        ref = notify(report.summary_text(inbox_bytes if finished else None))  # type: ignore[arg-type]
        if ref is not None:
            try:
                messenger.send_file(path, thread=ref)  # 네트워크: 저장소 멈춤으로 보지 않는다
            except (MessengerError, OSError) as e:
                log(f"메신저 오류(무시): {type(e).__name__}: {e}")
            room_of = getattr(messenger, "thread_room", None)  # Works: 본문 답글이 만든 스레드 방 (설계 6.3)
            room = room_of(ref) if callable(room_of) else None
            try:
                io(lambda: report.add_message_ref(ref, room), "message_ref 쓰기")  # type: ignore[union-attr]
            except Exception as e:
                log(f"message_ref를 쓰지 못함: {type(e).__name__}: {e}")
    _send_questions(cfg, today, ctx, messenger, ref, log, io)
    real_failure = failed is not None and not failed.stuck

    last_run_written = False
    try:
        io(lambda: write_last_run(cfg, LastRun(today, cfg.device, __version__, run_id, now.isoformat(),
                                               _now().isoformat(), "failed" if failed else "ok",
                                               failed.step if failed else None)), "last-run 쓰기")
        last_run_written = io.ok
    except Exception as e:
        log(f"last-run을 쓰지 못함: {type(e).__name__}: {e}")
    if real_failure:  # 실패 알림은 여기 한 곳에서 한 번만, 실제로 남긴 것을 보고 말한다 (리뷰 6-1)
        notify(_failure_text(failed, report_written=path is not None,  # type: ignore[arg-type]
                             last_run_written=last_run_written))
    if io.ok or real_failure:
        try:
            local_set(cfg, "failed" if failed else "done", today, sb_home)
        except OSError as e:
            log(f"로컬 표시를 쓰지 못함: {e}")
    return io.ok


def _failure_text(failed: _Failed, *, report_written: bool, last_run_written: bool) -> str:
    """진짜 실패 알림 문구. 남기지 못한 것만 정확히 말한다(글만 보내므로 저장소가 멈춰도 보낼 수 있다)."""
    text = f"Second Brain: 오늘 정리가 {failed.step}에서 멈춤 ({failed.reason})"
    missing = [name for name, done in (("보고 노트", report_written), ("last-run", last_run_written)) if not done]
    if missing:
        text += f". 저장소가 응답하지 않거나 쓰지 못해 {'·'.join(missing)}을(를) 남기지 못함"
    return text


def _send_questions(cfg: Config, today: str, ctx: Optional[RunContext], messenger: Messenger,
                    thread: Optional[str], log: Callable[[str], None], io: Optional[_Io] = None) -> None:
    """새 질문과 답 없는 질문을 보낸다. 오늘 이미 보낸 질문은 다시 보내지 않는다 (설계 12)."""
    io = io or _Io(log)
    if not io.ok:
        return
    pending = list(ctx.questions) if ctx is not None else []
    try:  # 읽기가 실패해도 오늘의 새 질문(ctx.questions)은 보낸다 (리뷰 3-2)
        seen = {q.qid for q in pending}
        stored = io(lambda: open_questions(cfg, on_error=log), "질문 읽기", [])
        pending += [q for q in stored if q.qid not in seen]  # type: ignore[union-attr]
    except Exception as e:
        log(f"WARN 질문을 읽지 못함: {type(e).__name__}: {e}")
    for q in pending:
        if not io.ok:
            log(f"저장소가 응답하지 않아 질문을 보내지 못함: {q.qid}")
            continue
        try:
            # 보내기 전에 저장한다: 보내기가 실패해도 open으로 남아 다음 실행에서 다시 보낸다 (리뷰 3-3)
            io(lambda: record_question(cfg, q), "질문 저장")
            asked = io(lambda: question_asked(cfg, q.qid), "질문 기록 읽기")
            if not io.ok or today in (asked or []):  # type: ignore[operator]
                continue
            known = io(lambda: question_ref(cfg, q.qid), "질문 ref 읽기", (None, None))
            reask = getattr(messenger, "reask", None)
            from sb.messenger.works_msg import parse_key
            # Works: 같은 질문 글의 스레드에서 다시 묻는다(사용자 결정). Slack 때 ref면 새로 묻는다
            if callable(reask) and known and known[0] and parse_key(known[0]) is not None:
                room = reask(q, known[0])
                io(lambda: set_question_ref(cfg, q.qid, thread_room=room), "질문 ref 쓰기")
            else:
                ref = messenger.ask(q, thread=thread)
                if ref:
                    io(lambda: set_question_ref(cfg, q.qid, ref=ref), "질문 ref 쓰기")
            io(lambda: mark_asked(cfg, q.qid, today), "질문 기록 쓰기")
            log(f"질문 보냄: {q.qid}")
        except (MessengerError, OSError, StateError) as e:
            log(f"질문을 보내지 못함 ({q.qid}): {type(e).__name__}: {e}")


# ---- doctor ----

def _ok(ok: bool, text: str) -> str:
    return f"{'OK' if ok else 'FAIL'} {text}"


def doctor(cfg: Config, now: datetime, launchd_check: bool = False, *, sb_home: Path = SB_HOME,
           access=drive.check_access, ping=llm.ping, run=subprocess.run) -> List[str]:
    """설정·접근 판정·lock·last-run·LaunchAgent·ping을 한 줄씩 본다. launchd_check면 launchd 아래 ping도."""
    lines = [_ok(True, f"설정: {cfg.purpose}/{cfg.device}, brain {cfg.brain_root}")]
    finished, exists = call_within(lambda: cfg.brain_root.is_dir(), IO_BUDGET, name="sb-doctor")
    lines.append(_ok(bool(finished and exists), "저장소 있음" if finished and exists
                     else ("저장소를 확인하지 못함 (멈춘 마운트?)" if not finished else "저장소가 없음")))
    slot = local_get(cfg, "probe-slot", sb_home)
    acc = access(cfg, now, sb_home, record=False)  # doctor는 판정 상태를 바꾸지 않는다 (리뷰 3-9)
    lines.append(_ok(acc.ok, f"접근 판정: {acc.state} {acc.reason} (지금 칸 {slot or '-'})"))
    stuck_text = f"{IO_BUDGET:g}초 안에 읽지 못함 (멈춘 마운트?)"
    try:
        lock_info = _within(lambda: read_json(state_dir(cfg) / "lock"), "lock 읽기")
        if lock_info is None:
            lines.append(_ok(True, "lock 없음"))
        else:
            lines.append(_ok(True, f"lock: {lock_info.get('holder')}@{lock_info.get('device')}"  # type: ignore
                                   f" 만료 {lock_info.get('expires_at')}"))  # type: ignore[union-attr]
    except StorageTimeout:
        lines.append(_ok(False, f"lock을 {stuck_text}"))
    except (StateError, OSError) as e:
        lines.append(_ok(True, f"lock 깨짐 (다음 실행이 넘겨받음): {e}"))
    try:
        lr = _within(lambda: read_last_run(cfg), "last-run 읽기")  # type: ignore[assignment]
        if lr is None:
            lines.append(_ok(True, "last-run 없음"))
        else:
            lines.append(_ok(not newer_than_me(lr), f"last-run: {lr.date} {lr.status}"
                             f"{' (' + lr.failed_step + ')' if lr.failed_step else ''} {lr.device} sb {lr.sb_version}"))
    except StorageTimeout:
        lines.append(_ok(False, f"last-run을 {stuck_text}"))
    except (StateError, OSError) as e:
        lines.append(_ok(False, f"last-run을 읽지 못함: {e}"))
    marks = ", ".join(f"{k}={local_get(cfg, k, sb_home) or '-'}" for k in ("done", "failed", "last-kick"))
    lines.append(_ok(True, f"로컬 표시: {marks}"))
    try:
        pending_waits = waits.all_waits(cfg, sb_home=sb_home)
    except OSError as e:  # waits를 부르는 곳은 모두 OSError를 잡고 남긴다 (리뷰 5-4)
        pending_waits = []
        lines.append(_ok(False, f"다시 보는 상태를 읽지 못함: {type(e).__name__}: {e}"))
    for w in pending_waits:  # 다시 보는 중인 상태와 이어진 시간 (리뷰 4-A)
        lines.append(_ok(not w.overdue, f"다시 보는 중: {w.key} {w.waited / 3600:.1f}시간째 ({w.reason})"))
    try:
        from sb import launchd
        label = launchd.routine_label(cfg.purpose)
        lines.append(_ok(launchd.is_loaded(label, run=run), f"LaunchAgent {label}"))
    except ImportError:
        lines.append(_ok(False, "LaunchAgent: sb.launchd 없음"))
    lines.append(_ping_line(cfg, ping))
    if launchd_check:
        lines.append(_launchd_ping(cfg, run))
    return lines


def _ping_line(cfg: Config, ping=llm.ping) -> str:
    try:
        r = ping(cfg.brain_root)
        return _ok(True, f"claude -p: {r.data.get('first_line')!r} ({r.num_turns} turns, ${r.cost_usd})")
    except llm.LlmError as e:
        return _ok(False, f"claude -p: {e}")


def _brain_read_line(cfg: Config) -> str:
    """이 프로세스가 brain 파일을 읽는지. launchd 아래에서는 macOS TCC가 막을 수 있다 (D91)."""
    path = cfg.brain_root / "important" / "index.md"
    try:
        finished, _ = call_within(lambda: path.read_bytes()[:64], IO_BUDGET, name="sb-doctor")
    except OSError as e:
        return _ok(False, f"brain 읽기: {type(e).__name__}: {e}")
    return _ok(bool(finished), "brain 읽기" if finished else f"brain 읽기: {IO_BUDGET:g}초 안에 끝나지 않음")


def _ping_only_line(cfg: Config, ping=llm.ping) -> str:
    """launchd 아래 doctor(--ping-only)의 한 줄. brain을 못 읽으면 ping은 하지 않는다: 같은 까닭으로
    claude -p도 막혀 시간 제한까지 멈춘다(routine-probe.md 6절)."""
    read = _brain_read_line(cfg)
    return read if not read.startswith("OK") else _ping_line(cfg, ping)


LAUNCHD_WAIT = 180


def _launchd_ping(cfg: Config, run=subprocess.run, wait: float = LAUNCHD_WAIT,
                  sleep=time.sleep, monotonic=time.monotonic, home: Optional[Path] = None) -> str:
    """launchctl submit으로 sb-launcher를 거쳐 `sb routine doctor --ping-only --out <파일>`을 launchd 아래에서
    돌린다. LaunchAgent와 같은 길이라, 루틴이 brain을 읽고 claude -p를 부를 수 있는지 그대로 본다 (D91)."""
    from sb import launchd
    home = Path(home) if home is not None else Path.home()
    launcher = launchd.launcher_path(home)
    if not os.access(str(launcher), os.X_OK):
        return _ok(False, f"launchd: 실행 파일이 없음 ({launcher}). sb install을 다시 실행하세요")
    label = f"dev.second-brain.{cfg.purpose}.doctor"
    out = SB_HOME / "logs" / f"doctor-launchd-{os.getpid()}.txt"
    sb_bin = Path(__file__).resolve().parents[2] / "bin" / "sb"
    env_path = f"{home}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    try:
        out.unlink()
    except FileNotFoundError:
        pass
    argv = ["launchctl", "submit", "-l", label, "--",
            *launchd.launched(home, ["/usr/bin/env", f"PATH={env_path}", "SB_DISABLE_HOOKS=1",
                                     launchd.PYTHON, str(sb_bin), "routine", "doctor",
                                     "--ping-only", "--out", str(out)])]
    proc = run(argv, capture_output=True, text=True)
    if proc.returncode != 0:
        return _ok(False, f"launchd: launchctl submit 실패 ({proc.returncode}): {(proc.stderr or '').strip()}")
    try:
        deadline = monotonic() + wait
        while monotonic() < deadline:
            if out.exists() and out.read_text(encoding="utf-8").endswith("\n"):
                break
            sleep(2)
    finally:
        # submit 작업은 끝나도 다시 띄워지므로 결과를 본 즉시 지운다 (routine-probe.md 2절)
        run(["launchctl", "remove", label], capture_output=True, text=True)
    # 권한 확인 창이 떠 있으면 파일 열기가 거부되지 않고 멈춘다(routine-probe.md 6절). 시간 초과에는 그 안내를 붙인다.
    pending_hint = f" — 화면에 macOS 권한 확인 창({launcher.name})이 떠 있으면 허용한 뒤 다시 확인하세요"
    if not out.exists():
        return _ok(False, f"launchd: {wait:g}초 안에 결과가 없음") + pending_hint
    text = out.read_text(encoding="utf-8").strip()
    try:
        out.unlink()
    except OSError:
        pass
    ok = text.startswith("OK")
    line = _ok(ok, "launchd " + text.split(" ", 1)[-1] if text else "launchd: 빈 결과")
    if text.startswith("FAIL") and "끝나지 않음" in text:
        line += pending_hint
    if text.startswith("FAIL brain 읽기"):
        line += (f" — 시스템 설정 > 개인정보 보호 및 보안 > 전체 디스크 접근 권한에 {launcher}를 더한 뒤"
                 " 다시 확인하세요")
    return line
