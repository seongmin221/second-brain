"""sb 명령의 하위 명령 분기."""
from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path
from typing import List

from sb.config import DEFAULT_CONFIG_PATH, LOG_DIR

USAGE = "사용법: sb <hook|note|roots|install> ...\n"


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
    if not brain_available(cfg):
        sys.stderr.write(f"sb roots: 저장소가 없음: {cfg.brain_root}\n")
        return 1
    roots = search_roots(cfg)
    from sb import fetch
    _, failed, finished = fetch.fetch_tree(roots, fetch.FETCH_BUDGET)  # rg가 dataless 파일을 못 열어서 (D85)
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
    except (ConfigError, InstallError) as e:
        sys.stderr.write(f"sb install: {e}\n")
        return 1
    sys.stdout.write("\n".join(done) + "\n")
    return 0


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
        return _note(args)
    if cmd == "roots":
        code = _roots(args)
        _exit_if_reads_pending(code)
        return code
    if cmd == "install":
        return _install(args)
    sys.stderr.write(USAGE)
    return 2
