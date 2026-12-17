"""설치: 설정 파일, brain 저장소 뼈대, 링크, ~/.claude/settings.json hook 병합 (D22, D64)."""
from __future__ import annotations

import copy
import json
import os
import re
import shlex
import shutil
from datetime import datetime
from pathlib import Path
from typing import Callable, List, Optional

from sb.config import Config, ConfigError, config_from_dict, config_to_dict
from sb.fsio import atomic_write_text

SB_MARKER = "/.local/bin/sb hook "
_SB_HOOK_RE = re.compile(r"/\.local/bin/sb'? hook ")
HOOK_TIMEOUT = 10
ALLOW = ("Bash(sb-note:*)", "Bash(sb roots)")
BRAIN_DIRS = ("inbox", "base", "important", "projects", "topics", "reports", "usage", "state",
              "archive/inbox", "archive/versions")
_SEEDS = {
    "important/index.md": "# 장기기억\n\n<!-- 중앙 루틴이 만든다. 손으로 고치지 않는다 (D22). -->\n",
    "base/index.md": "# 단기기억\n\n<!-- 중앙 루틴이 만든다. 손으로 고치지 않는다 (D22). -->\n",
}


class InstallError(Exception):
    pass


# install 명령이 정하는 설정 키. 나머지(messenger, 뒤 단계가 더할 키)는 다시 설치해도 유지한다.
INSTALL_KEYS = ("version", "purpose", "device", "brain_root")


def _read_existing_config(path: Path) -> Optional[dict]:
    """읽을 수 있고 올바른 설정이면 원래 dict, 아니면 None (그때만 새로 쓴다)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        config_from_dict(data)
    except (OSError, ValueError, ConfigError):
        return None
    return data


def _norm(conf: dict, key: str) -> object:
    if key == "brain_root":
        return str(Path(conf[key]).expanduser())
    return conf.get(key)


def _is_sb_hook(hook: object) -> bool:
    return isinstance(hook, dict) and bool(_SB_HOOK_RE.search(str(hook.get("command", ""))))


def merge_settings(settings: dict, sb_bin: Path) -> dict:
    out = copy.deepcopy(settings)
    hooks = out.setdefault("hooks", {})
    for event in list(hooks):
        kept = []
        for entry in hooks[event] or []:
            inner = entry.get("hooks", []) if isinstance(entry, dict) else []
            remaining = [h for h in inner if not _is_sb_hook(h)]
            if len(remaining) != len(inner) and not remaining:
                continue  # sb hook만 있던 항목은 통째로 지운다
            if len(remaining) != len(inner):
                entry = {**entry, "hooks": remaining}
            kept.append(entry)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]

    def cmd(event: str) -> dict:
        # 홈 경로에 공백이 있어도 셸이 나누지 않게 따옴표로 감싼다 (_SB_HOOK_RE가 sb' hook 꼴도 알아본다).
        return {"type": "command", "command": f"{shlex.quote(str(sb_bin))} hook {event}", "timeout": HOOK_TIMEOUT}

    hooks.setdefault("UserPromptSubmit", []).append({"hooks": [cmd("user-prompt")]})
    hooks.setdefault("PreToolUse", []).append({"matcher": "Read", "hooks": [cmd("pre-tool-use")]})  # D85
    hooks.setdefault("PostToolUse", []).append({"matcher": "AskUserQuestion|Read", "hooks": [cmd("post-tool-use")]})
    hooks.setdefault("Stop", []).append({"hooks": [cmd("stop")]})
    hooks.setdefault("SessionStart", []).append({"hooks": [cmd("session-start")]})
    allow = out.setdefault("permissions", {}).setdefault("allow", [])
    for rule in ALLOW:
        if rule not in allow:
            allow.append(rule)
    return out


def _check_brain_parent(brain_root: Path) -> None:
    if not brain_root.parent.is_dir():
        raise InstallError(f"저장소 상위 폴더가 없음 (클라우드 드라이브가 없거나 경로가 틀림): {brain_root.parent}")


def init_brain(brain_root: Path) -> List[str]:
    _check_brain_parent(brain_root)
    done = []
    for d in BRAIN_DIRS:
        p = brain_root / d
        existed = p.is_dir()
        # 두 번·동시 실행, iCloud가 같은 폴더를 함께 만드는 경우에도 실패하지 않게 exist_ok
        p.mkdir(parents=True, exist_ok=True)
        if not existed:
            done.append(f"폴더 만듦: {p}")
    for rel, text in _SEEDS.items():
        p = brain_root / rel
        if not p.exists():
            atomic_write_text(p, text)
            done.append(f"시드 만듦: {p}")
    return done


def _check_link(dst: Path) -> None:
    if (dst.exists() or dst.is_symlink()) and not dst.is_symlink():
        raise InstallError(f"링크가 아닌 파일이 이미 있음 (덮지 않음): {dst}")


def link(src: Path, dst: Path) -> str:
    _check_link(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.is_symlink():
        if os.readlink(dst) == str(src):
            return f"링크 그대로: {dst}"
        dst.unlink()
    os.symlink(str(src), str(dst))
    return f"링크: {dst} → {src}"


def _read_settings(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise InstallError(f"settings.json을 읽지 못함 (고치지 않음): {path} ({e})") from e
    if not isinstance(data, dict):
        raise InstallError(f"settings.json이 JSON 객체가 아님: {path}")
    return data


def _install_agents(app: Path, cfg: Config, home: Path, messenger: object, launcher_ok: bool,
                    launchctl_run: Optional[Callable]) -> List[str]:
    """루틴 LaunchAgent를 올리고, 봇은 메신저가 slack·works일 때만 두고 아니면 있던 것을 내린다.
    sb-launcher가 없으면(D91) 올리거나 바꾸지 않는다: python을 바로 띄우는 job은 brain을 읽지 못한다.
    내리는 것은 실행 파일과 상관없으므로 그때도 한다."""
    from sb import launchd
    done: List[str] = []
    slack = isinstance(messenger, dict) and messenger.get("type") in ("slack", "works")  # 상주 봇이 필요한 메신저
    if not launcher_ok:
        done.append("경고: launchd 실행 파일이 없어 LaunchAgent를 올리거나 바꾸지 않음."
                    " Xcode Command Line Tools(xcode-select --install)를 설치한 뒤 sb install을 다시 실행하세요")
    else:
        done.append(launchd.install_agent(launchd.routine_plist(home, cfg.purpose, app), home, run=launchctl_run))
    if slack and launcher_ok:
        done.append(launchd.install_agent(launchd.bot_plist(home, cfg.purpose, app), home, run=launchctl_run,
                                          restart=True))  # 봇은 새 코드로 다시 띄운다 (리뷰 3-1)
    elif not slack:
        removed = launchd.remove_agent(launchd.bot_label(cfg.purpose), home, run=launchctl_run)
        if removed:
            done.append(removed)
    return done


def install(app: Path, cfg: Config, home: Path, now: datetime, force_config: bool = False,
            launchctl_run: Optional[Callable] = None) -> List[str]:
    sb_home = home / ".second-brain"
    config_path = sb_home / "config.json"
    settings_path = home / ".claude" / "settings.json"
    links = [
        (app / "bin" / "sb", home / ".local" / "bin" / "sb"),
        (app / "bin" / "sb-note", home / ".local" / "bin" / "sb-note"),
        (app / "skill" / "second-brain", home / ".claude" / "skills" / "second-brain"),
    ]
    new_conf = config_to_dict(cfg)

    # 사전 점검: 하나라도 걸리면 아무것도 쓰지 않는다
    write_config = True
    if config_path.exists():
        existing = _read_existing_config(config_path)
        if existing is not None:
            # install이 정하는 값만 비교하고, messenger와 1단계가 모르는 키는 그대로 이어 쓴다
            new_conf = {**existing, **{k: new_conf[k] for k in INSTALL_KEYS}}
            same = all(_norm(existing, k) == new_conf[k] for k in INSTALL_KEYS if k != "version")
        else:
            same = False
        if same:
            write_config = False
        elif not force_config:
            raise InstallError(f"설정 파일이 이미 있고 내용이 다름 (--force-config로 덮음): {config_path}")
    _check_brain_parent(cfg.brain_root)
    for _, dst in links:
        _check_link(dst)
    settings = _read_settings(settings_path)

    done: List[str] = []
    for d in ("logs", "run"):
        (sb_home / d).mkdir(parents=True, exist_ok=True)
    done += init_brain(cfg.brain_root)
    done += [link(src, dst) for src, dst in links]
    from sb.session_start import refresh_longterm_cache
    done += refresh_longterm_cache(cfg, sb_home)
    merged = merge_settings(settings, home / ".local" / "bin" / "sb")
    if merged != settings:
        if settings_path.exists():
            backup = settings_path.with_name(f"settings.json.bak-{now.strftime('%Y%m%d%H%M%S')}")
            shutil.copy2(str(settings_path), str(backup))
            done.append(f"백업: {backup}")
        atomic_write_text(settings_path, json.dumps(merged, ensure_ascii=False, indent=2) + "\n")
        done.append(f"hook 등록: {settings_path}")
    else:
        done.append(f"hook 그대로: {settings_path}")
    # 중앙 루틴·봇 LaunchAgent (D86)는 sb-launcher를 거쳐 뜬다 (D91).
    from sb import launchd
    launcher_ok, launcher_line = launchd.build_launcher(app, home)
    done.append(launcher_line)
    done += _install_agents(app, cfg, home, new_conf.get("messenger"), launcher_ok, launchctl_run)
    # 설정은 마지막에 쓴다: 중간에 OSError(권한 등)로 멈추면 config.json이 남지 않아 "설치됨"으로 보이지 않는다.
    if write_config:
        atomic_write_text(config_path, json.dumps(new_conf, ensure_ascii=False, indent=2) + "\n")
        done.append(f"설정 씀: {config_path}")
    else:
        done.append(f"설정 그대로: {config_path}")
    return done
