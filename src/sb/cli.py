"""sb 명령의 하위 명령 분기."""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from typing import List

from sb.config import DEFAULT_CONFIG_PATH, LOG_DIR

USAGE = "사용법: sb <hook|note|roots|install|routine|bot> ...\n"


def _config_path() -> Path:
    return Path(os.environ["SB_CONFIG"]) if os.environ.get("SB_CONFIG") else DEFAULT_CONFIG_PATH


def _hook(args: List[str]) -> int:
    from sb.hooks import run_hook
    try:
        stdin_text = sys.stdin.read()
    except Exception:
        stdin_text = ""
    out = run_hook(args[0] if args else "", stdin_text, os.environ,
                   datetime.now().astimezone(), _config_path(), LOG_DIR)
    if out:
        sys.stdout.write(out)
    sys.stdout.flush()
    sys.stderr.flush()
    from sb.session_start import reads_pending
    if reads_pending():  # 멈춘 마운트·내려받는 중인 파일에 막힌 읽기 스레드를 기다리지 않는다 (D83)
        os._exit(0)
    return 0


def _note(args: List[str]) -> int:
    from sb.note import run_note
    code, out, err = run_note(args, os.environ, os.getcwd(), datetime.now().astimezone(), _config_path())
    sys.stdout.write(out)
    sys.stderr.write(err)
    return code


def _roots(args: List[str]) -> int:
    from sb.config import ConfigError, brain_available, load_config, search_roots
    try:
        cfg = load_config(_config_path())
    except ConfigError as e:
        sys.stderr.write(f"sb roots: {e}\n")
        return 1
    import time

    from sb import fetch
    from sb.session_start import call_within
    start = time.monotonic()
    # 멈춘 마운트에서는 is_dir도 막힌다. 저장소 확인까지 스레드에서 하고, 내려받기는 남은 시간만 쓴다.
    try:
        checked, roots = call_within(lambda: search_roots(cfg) if brain_available(cfg) else None, fetch.FETCH_BUDGET)
    except OSError as e:  # 3.9의 is_dir는 EACCES·ETIMEDOUT 등을 다시 낸다. traceback 대신 알린다
        sys.stderr.write(f"sb roots: 저장소를 확인하지 못함 ({type(e).__name__}: {e}): {cfg.brain_root}\n")
        return 1
    if not checked:
        sys.stderr.write(f"sb roots: 저장소를 {fetch.FETCH_BUDGET:g}초 안에 확인하지 못함 (클라우드 드라이브가 멈췄을 수 있음): {cfg.brain_root}\n")
        return 1
    if roots is None:
        sys.stderr.write(f"sb roots: 저장소가 없음: {cfg.brain_root}\n")
        return 1
    remaining = max(0.0, fetch.FETCH_BUDGET - (time.monotonic() - start))
    _, failed, finished = fetch.fetch_tree(roots, remaining)  # rg가 dataless 파일을 못 열어서 (D85)
    if failed:
        sys.stderr.write(f"sb roots: {failed}개 파일을 내려받지 못함 (검색에서 빠질 수 있음)\n")
    if not finished:
        sys.stderr.write(f"sb roots: {fetch.FETCH_BUDGET:g}초 안에 다 내려받지 못함 (검색에서 빠질 수 있음)\n")
    lines = [f"# brain: {cfg.brain_root} ({cfg.purpose})"] + [str(p) for p in roots]
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def _install(args: List[str]) -> int:
    import argparse

    from sb.config import ConfigError, config_from_dict
    from sb.install import InstallError, install

    parser = argparse.ArgumentParser(prog="sb install")
    parser.add_argument("--purpose", required=True, choices=["personal", "work"])
    parser.add_argument("--device", required=True)
    parser.add_argument("--brain-root", required=True)
    parser.add_argument("--force-config", action="store_true")
    ns = parser.parse_args(args)
    try:
        brain_root = os.path.abspath(os.path.expanduser(ns.brain_root))  # 상대 경로는 지금 폴더 기준으로 고정
        cfg = config_from_dict({"purpose": ns.purpose, "device": ns.device,
                                "brain_root": brain_root, "messenger": None})
        app = Path(__file__).resolve().parents[2]
        done = install(app, cfg, Path.home(), datetime.now().astimezone(), ns.force_config)
    except (ConfigError, InstallError, OSError) as e:  # 사전 점검 뒤 폴더·링크·파일 쓰기의 권한 오류 등도 traceback 없이 알린다
        sys.stderr.write(f"sb install: {e}\n")
        return 1
    sys.stdout.write("\n".join(done) + "\n")
    return 0


def _load_cfg(prog: str):
    from sb.config import ConfigError, load_config
    try:
        return load_config(_config_path())
    except ConfigError as e:
        sys.stderr.write(f"{prog}: {e}\n")
        return None


def _routine(args: List[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="sb routine")
    sub = parser.add_subparsers(dest="cmd")
    p_run = sub.add_parser("run")
    p_run.add_argument("--force", action="store_true")
    sub.add_parser("status")
    p_doc = sub.add_parser("doctor")
    p_doc.add_argument("--launchd", action="store_true")
    p_doc.add_argument("--ping-only", action="store_true")
    p_doc.add_argument("--out")
    sub.add_parser("kick")
    ns = parser.parse_args(args)
    if ns.cmd is None:
        parser.print_usage(sys.stderr)
        return 2
    cfg = _load_cfg("sb routine")
    if cfg is None:
        return 1
    now = datetime.now().astimezone()
    if ns.cmd == "run":
        from sb.routine import run
        result = run(cfg, now, force=ns.force)
        sys.stdout.write(f"{result.status}: {result.reason}\n")
        return 1 if result.status == "failed" else 0
    if ns.cmd == "status":
        return _routine_status(cfg)
    if ns.cmd == "doctor":
        from sb import routine
        if ns.ping_only:
            line = routine._ping_only_line(cfg)
            if ns.out:
                from sb.fsio import atomic_write_text
                atomic_write_text(Path(ns.out), line + "\n")
            sys.stdout.write(line + "\n")
            return 0 if line.startswith("OK") else 1
        lines = routine.doctor(cfg, now, launchd_check=ns.launchd)
        sys.stdout.write("\n".join(lines) + "\n")
        return 0 if all(l.startswith("OK") for l in lines) else 1
    if ns.cmd == "kick":
        from sb import launchd
        launchd.kickstart(launchd.routine_label(cfg.purpose))
        sys.stdout.write(f"깨움: {launchd.routine_label(cfg.purpose)}\n")
        return 0
    return 2


def _routine_status(cfg) -> int:
    import json as _json

    from sb.routine import IO_BUDGET, StorageTimeout, _within
    from sb.state import StateError, local_get, read_json, read_last_run, state_dir
    out = []
    stuck = f"{IO_BUDGET:g}초 안에 읽지 못함 (멈춘 마운트?)"  # 리뷰 1-4: 멈춘 마운트에 붙잡히지 않는다
    try:
        lr = _within(lambda: read_last_run(cfg), "last-run 읽기")
        out.append(f"last-run: {_json.dumps(lr.__dict__, ensure_ascii=False) if lr else '없음'}")
    except StorageTimeout:
        out.append(f"last-run: {stuck}")
    except (StateError, OSError) as e:
        out.append(f"last-run: 읽지 못함 ({e})")
    try:
        lock = _within(lambda: read_json(state_dir(cfg) / "lock"), "lock 읽기")
        out.append(f"lock: {_json.dumps(lock, ensure_ascii=False) if lock else '없음'}")
    except StorageTimeout:
        out.append(f"lock: {stuck}")
    except (StateError, OSError) as e:
        out.append(f"lock: 깨짐 ({e})")
    for name in ("done", "failed", "last-kick", "probe-slot", "probe-ts-a", "probe-ts-b", "probe-judged"):
        out.append(f"{name}: {local_get(cfg, name) or '-'}")
    sys.stdout.write("\n".join(out) + "\n")
    return 0


def _bot(args: List[str]) -> int:
    if not args or args[0] != "run":
        sys.stderr.write("사용법: sb bot run\n")
        return 2
    from sb.config import SB_HOME
    pydeps = str(SB_HOME / "pydeps")
    if pydeps not in sys.path:
        sys.path.insert(0, pydeps)  # 봇만 외부 패키지(slack_sdk)를 쓴다 (결정 B1)
    from sb import bot
    return bot.main(args[1:])


def _utf8_stdio() -> None:
    """hook 입력·출력은 UTF-8 JSON이다. 로캘이 UTF-8이 아니어도 깨지거나 인코딩 오류로 죽지 않게 맞춘다."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _exit_if_reads_pending(code: int) -> None:
    from sb.session_start import reads_pending
    if reads_pending():  # 막힌 읽기·내려받기 스레드를 기다리지 않는다 (D83, D85)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)


def _exit_on_sigterm() -> None:
    """launchd가 job을 내리거나 지울 때 보내는 SIGTERM(sb-launcher가 넘기는 SIGHUP도)을 SystemExit으로 바꾼다.
    기본 동작(바로 죽음)이면 finally가 돌지 않아, 새 그룹에서 띄운 claude가 남고 lock도 풀리지 않는다
    (llm.run_group, routine.run). SIGINT는 원래 KeyboardInterrupt라 finally가 돈다."""
    import signal

    def stop(signum, frame):
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)


def main(argv: List[str]) -> int:
    _utf8_stdio()
    from sb import fsio
    fsio.allow_dataless_download()  # D85: 이 프로세스가 dataless brain 파일을 내려받게 한다
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    cmd, args = argv[0], argv[1:]
    if cmd == "hook":
        return _hook(args)
    if cmd == "note":
        code = _note(args)
        _exit_if_reads_pending(code)  # 멈춘 마운트에 막힌 쓰기 스레드를 기다리지 않는다
        return code
    if cmd == "roots":
        code = _roots(args)
        _exit_if_reads_pending(code)
        return code
    if cmd == "install":
        code = _install(args)
        _exit_if_reads_pending(code)  # 끝의 refresh_longterm_cache가 읽기 스레드를 남길 수 있다
        return code
    if cmd == "routine":
        _exit_on_sigterm()
        try:
            code = _routine(args)
        except SystemExit as e:  # 멈춤 신호로 끝나도 막힌 읽기 스레드를 기다리지 않는다
            _exit_if_reads_pending(e.code if isinstance(e.code, int) else 1)
            raise
        _exit_if_reads_pending(code)  # 멈춘 마운트에 막힌 읽기 스레드를 기다리지 않는다
        return code
    if cmd == "bot":
        _exit_on_sigterm()
        return _bot(args)
    sys.stderr.write(USAGE)
    return 2
