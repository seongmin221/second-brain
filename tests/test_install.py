from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from sb.config import Config
from sb.install import BRAIN_DIRS, InstallError, init_brain, install, merge_settings

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=timezone(timedelta(hours=9)))
REPO = Path(__file__).resolve().parent.parent
SB = Path("/h/.local/bin/sb")
EXISTING = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "~/.claude/scripts/recap.sh"}]}],
                      "Stop": [{"hooks": [{"type": "command", "command": "notify.sh"}]}]},
            "permissions": {"allow": ["Bash(git status:*)"]},
            "model": "opus"}


def cmds(settings, event):
    return [h["command"] for e in settings["hooks"].get(event, []) for h in e["hooks"]]


def test_merge_keeps_existing_and_adds_sb():
    out = merge_settings(EXISTING, SB)
    assert "notify.sh" in cmds(out, "Stop") and "/h/.local/bin/sb hook stop" in cmds(out, "Stop")
    assert "~/.claude/scripts/recap.sh" in cmds(out, "SessionStart")
    assert "/h/.local/bin/sb hook session-start" in cmds(out, "SessionStart")
    assert cmds(out, "UserPromptSubmit") == ["/h/.local/bin/sb hook user-prompt"]
    assert out["hooks"]["PostToolUse"][0]["matcher"] == "AskUserQuestion|Read"
    assert cmds(out, "PostToolUse") == ["/h/.local/bin/sb hook post-tool-use"]
    assert out["hooks"]["PreToolUse"][0]["matcher"] == "Read"
    assert cmds(out, "PreToolUse") == ["/h/.local/bin/sb hook pre-tool-use"]
    assert all(h["timeout"] == 10 for ev in ("UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SessionStart")
               for e in out["hooks"][ev] for h in e["hooks"] if "/.local/bin/sb hook" in h["command"])
    assert not any("matcher" in e for e in out["hooks"]["SessionStart"] if "sb hook" in e["hooks"][0]["command"])
    assert {"Bash(sb-note:*)", "Bash(sb roots)", "Bash(git status:*)"} <= set(out["permissions"]["allow"])
    assert out["model"] == "opus"
    assert len(EXISTING["hooks"]["SessionStart"]) == 1 and "UserPromptSubmit" not in EXISTING["hooks"]


def test_merge_is_idempotent():
    once = merge_settings(EXISTING, SB)
    assert merge_settings(once, SB) == once


def test_merge_replaces_old_sb_path():
    old = merge_settings({}, Path("/old/.local/bin/sb"))
    out = merge_settings(old, SB)
    assert cmds(out, "Stop") == ["/h/.local/bin/sb hook stop"]


def test_merge_empty_settings():
    out = merge_settings({}, SB)
    assert set(out["hooks"]) == {"UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SessionStart"}


def fake_app(tmp_path):
    app = tmp_path / "app"
    (app / "bin").mkdir(parents=True)
    for n in ("sb", "sb-note"):
        (app / "bin" / n).write_text("#!/bin/sh\n", encoding="utf-8")
    (app / "skill" / "second-brain").mkdir(parents=True)
    (app / "launcher").mkdir()
    shutil.copy2(REPO / "launcher" / "sb-launcher.c", app / "launcher" / "sb-launcher.c")
    return app


@pytest.fixture
def env(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(EXISTING), encoding="utf-8")
    cloud = tmp_path / "cloud"
    cloud.mkdir()
    cfg = Config("personal", "macbook-air", cloud / "second-brain", None)
    return fake_app(tmp_path), home, cfg


def test_install_creates_everything(env):
    app, home, cfg = env
    done = install(app, cfg, home, NOW)
    assert done
    for d in BRAIN_DIRS:
        assert (cfg.brain_root / d).is_dir()
    assert (cfg.brain_root / "important" / "index.md").read_text(encoding="utf-8").startswith("# 장기기억")
    assert (cfg.brain_root / "base" / "index.md").read_text(encoding="utf-8").startswith("# 단기기억")
    assert os.readlink(home / ".local" / "bin" / "sb") == str(app / "bin" / "sb")
    assert os.readlink(home / ".local" / "bin" / "sb-note") == str(app / "bin" / "sb-note")
    assert os.readlink(home / ".claude" / "skills" / "second-brain") == str(app / "skill" / "second-brain")
    conf = json.loads((home / ".second-brain" / "config.json").read_text(encoding="utf-8"))
    assert conf == {"version": 1, "purpose": "personal", "device": "macbook-air",
                    "brain_root": str(cfg.brain_root), "messenger": None}
    assert (home / ".second-brain" / "logs").is_dir() and (home / ".second-brain" / "run").is_dir()
    settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert f"{home}/.local/bin/sb hook stop" in cmds(settings, "Stop") and "notify.sh" in cmds(settings, "Stop")
    backups = list((home / ".claude").glob("settings.json.bak-*"))
    assert [b.name for b in backups] == ["settings.json.bak-20261205100000"]
    assert json.loads(backups[0].read_text(encoding="utf-8")) == EXISTING


def test_install_twice_is_stable(env):
    app, home, cfg = env
    install(app, cfg, home, NOW)
    first = (home / ".claude" / "settings.json").read_text(encoding="utf-8")
    install(app, cfg, home, NOW + timedelta(seconds=1))
    assert (home / ".claude" / "settings.json").read_text(encoding="utf-8") == first


def test_install_without_settings_file(env):
    app, home, cfg = env
    (home / ".claude" / "settings.json").unlink()
    install(app, cfg, home, NOW)
    settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert "Stop" in settings["hooks"]


def test_install_keeps_existing_index(env):
    app, home, cfg = env
    (cfg.brain_root / "important").mkdir(parents=True)
    (cfg.brain_root / "important" / "index.md").write_text("기존", encoding="utf-8")
    install(app, cfg, home, NOW)
    assert (cfg.brain_root / "important" / "index.md").read_text(encoding="utf-8") == "기존"


def test_install_refuses_non_link(env):
    app, home, cfg = env
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".local" / "bin" / "sb").write_text("mine", encoding="utf-8")
    before = (home / ".claude" / "settings.json").read_text(encoding="utf-8")
    with pytest.raises(InstallError):
        install(app, cfg, home, NOW)
    assert (home / ".claude" / "settings.json").read_text(encoding="utf-8") == before
    assert not (home / ".second-brain" / "config.json").exists() and not cfg.brain_root.exists()


def test_install_refuses_different_config(env):
    app, home, cfg = env
    install(app, cfg, home, NOW)
    other = Config("work", "macbook-air", cfg.brain_root, None)
    with pytest.raises(InstallError):
        install(app, other, home, NOW)
    install(app, other, home, NOW, force_config=True)
    assert json.loads((home / ".second-brain" / "config.json").read_text(encoding="utf-8"))["purpose"] == "work"


def test_install_refuses_broken_settings(env):
    app, home, cfg = env
    (home / ".claude" / "settings.json").write_text("{", encoding="utf-8")
    with pytest.raises(InstallError):
        install(app, cfg, home, NOW)
    assert (home / ".claude" / "settings.json").read_text(encoding="utf-8") == "{"


def test_init_brain_parent_missing(tmp_path):
    with pytest.raises(InstallError):
        init_brain(tmp_path / "works-gone" / "second-brain")
    assert not (tmp_path / "works-gone").exists()


# --- install-app.sh: 임시 저장소를 clone해 실제로 설치 ---

def git(cwd, *args):
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def source_repo(tmp_path):
    src = tmp_path / "source"
    src.mkdir()
    for d in ("bin", "src", "skill", "scripts", "launcher"):
        shutil.copytree(REPO / d, src / d, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(REPO / "requirements-bot.txt", src / "requirements-bot.txt")
    git(src, "init", "-q", "-b", "main")
    git(src, "add", "-A")
    git(src, "commit", "-q", "-m", "init")
    return src


def fake_tools(tmp_path, pip_exit=0):
    """진짜 launchctl·PyPI에 닿지 않게: PATH 앞의 가짜 launchctl과 SB_PYTHON 대역. 부른 인자를 파일에 적는다."""
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir(exist_ok=True)
    lc = bin_dir / "launchctl"
    lc.write_text(f"#!/bin/sh\necho \"$@\" >> '{tmp_path / 'launchctl.log'}'\nexit 0\n")
    lc.chmod(0o755)
    for tool in ("cc", "codesign"):  # 진짜 빌드·서명 대신: cc는 -o 파일을 만든다
        t = bin_dir / tool
        t.write_text(f"#!/bin/sh\necho {tool} \"$@\" >> '{tmp_path / 'build.log'}'\n"
                     "while [ $# -gt 0 ]; do [ \"$1\" = -o ] && { printf '#!/bin/sh\\n' > \"$2\"; chmod +x \"$2\"; }; shift; done\n"
                     "exit 0\n")
        t.chmod(0o755)
    py = bin_dir / "fakepython"
    py.write_text(f"#!/bin/sh\necho \"$@\" >> '{tmp_path / 'pip.log'}'\nexit {pip_exit}\n")
    py.chmod(0o755)
    return {"PATH": f"{bin_dir}:{os.environ['PATH']}", "SB_PYTHON": str(py)}


def run_install_app(tmp_path, source, *extra, pip_exit=0):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (tmp_path / "cloud").mkdir(exist_ok=True)
    env = {"HOME": str(home), "SB_APP_DIR": str(tmp_path / "app"), **fake_tools(tmp_path, pip_exit)}
    return subprocess.run(
        ["bash", str(REPO / "scripts" / "install-app.sh"), "--source", str(source), *extra, "--",
         "--purpose", "personal", "--device", "macbook-air", "--brain-root", str(tmp_path / "cloud" / "second-brain")],
        capture_output=True, text=True, env=env)


def test_install_app_clones_and_installs(tmp_path, source_repo):
    r = run_install_app(tmp_path, source_repo)
    assert r.returncode == 0, r.stderr
    app = tmp_path / "app"
    head = subprocess.run(["git", "-C", str(app), "rev-parse", "--abbrev-ref", "HEAD"],
                          capture_output=True, text=True).stdout.strip()
    assert head == "HEAD"  # detached
    home = tmp_path / "home"
    assert os.path.realpath(home / ".local" / "bin" / "sb") == os.path.realpath(app / "bin" / "sb")
    assert (tmp_path / "cloud" / "second-brain" / "inbox").is_dir()
    r2 = run_install_app(tmp_path, source_repo)  # 다시 실행하면 갱신
    assert r2.returncode == 0, r2.stderr


def test_install_app_stops_on_dirty_app(tmp_path, source_repo):
    assert run_install_app(tmp_path, source_repo).returncode == 0
    (tmp_path / "app" / "bin" / "sb").write_text("changed", encoding="utf-8")
    r = run_install_app(tmp_path, source_repo)
    assert r.returncode != 0 and "커밋 안 된 변경" in r.stderr


def test_merge_quotes_path_with_space():
    sb = Path("/Users/John Smith/.local/bin/sb")
    out = merge_settings({}, sb)
    assert cmds(out, "Stop") == ["'/Users/John Smith/.local/bin/sb' hook stop"]
    assert merge_settings(out, sb) == out


def test_install_app_relative_source_updates(tmp_path, source_repo):
    assert run_install_app(tmp_path, source_repo).returncode == 0
    (source_repo / "NEW").write_text("x", encoding="utf-8")
    git(source_repo, "add", "-A")
    git(source_repo, "commit", "-q", "-m", "two")
    home = tmp_path / "home"
    env = {"HOME": str(home), "SB_APP_DIR": str(tmp_path / "app"), **fake_tools(tmp_path)}
    r = subprocess.run(
        ["bash", str(REPO / "scripts" / "install-app.sh"), "--source", ".", "--",
         "--purpose", "personal", "--device", "macbook-air", "--brain-root", str(tmp_path / "cloud" / "second-brain")],
        capture_output=True, text=True, env=env, cwd=str(source_repo))
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "app" / "NEW").exists()


# --- 재설치 때 messenger와 1단계가 모르는 키 유지 ---

def write_existing_config(home, cfg, **extra):
    conf = {"version": 1, "purpose": cfg.purpose, "device": cfg.device, "brain_root": str(cfg.brain_root),
            "messenger": {"type": "slack", "channel": "D123"}, "future_key": {"a": 1}}
    conf.update(extra)
    p = home / ".second-brain" / "config.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(conf, ensure_ascii=False), encoding="utf-8")
    return p, conf


def test_reinstall_same_values_keeps_messenger(env):
    app, home, cfg = env
    p, conf = write_existing_config(home, cfg)
    install(app, cfg, home, NOW)  # messenger가 있어도 같은 설정으로 본다
    assert json.loads(p.read_text(encoding="utf-8")) == conf


def test_force_config_keeps_messenger_and_unknown_keys(env):
    app, home, cfg = env
    p, conf = write_existing_config(home, cfg)
    other = Config("work", "macbook-pro", cfg.brain_root, None)
    install(app, other, home, NOW, force_config=True)
    after = json.loads(p.read_text(encoding="utf-8"))
    assert (after["purpose"], after["device"]) == ("work", "macbook-pro")
    assert after["messenger"] == {"type": "slack", "channel": "D123"}
    assert after["future_key"] == {"a": 1}


def test_different_values_without_force_still_refused(env):
    app, home, cfg = env
    write_existing_config(home, cfg)
    with pytest.raises(InstallError):
        install(app, Config("work", "macbook-air", cfg.brain_root, None), home, NOW)


def test_force_config_over_broken_file_writes_fresh(env):
    app, home, cfg = env
    p = home / ".second-brain" / "config.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{", encoding="utf-8")
    install(app, cfg, home, NOW, force_config=True)
    after = json.loads(p.read_text(encoding="utf-8"))
    assert after["purpose"] == "personal" and after["messenger"] is None


# --- D83 §4: 설치 끝에 장기기억 사본, 내려받기 막힘 경고 (D85) ---

def test_install_creates_longterm_cache(env):
    app, home, cfg = env
    (cfg.brain_root / "important").mkdir(parents=True)
    (cfg.brain_root / "important" / "index.md").write_text("- 패턴 A\n", encoding="utf-8")
    done = install(app, cfg, home, NOW)
    cache = home / ".second-brain" / "cache" / "personal" / "important-index.md"
    assert cache.read_text(encoding="utf-8") == "- 패턴 A\n"
    assert any("장기기억 사본" in d for d in done)


def test_install_seed_index_is_cached(env):
    app, home, cfg = env
    install(app, cfg, home, NOW)  # 시드 index.md도 사본으로
    assert (home / ".second-brain" / "cache" / "personal" / "important-index.md").exists()


def test_install_warns_when_download_blocked(env, monkeypatch):
    import errno
    import sb.session_start as ss
    app, home, cfg = env

    def deadlock(p):
        raise OSError(errno.EDEADLK, "Resource deadlock avoided")

    monkeypatch.setattr(ss, "_read_text", deadlock)
    (cfg.brain_root / "important").mkdir(parents=True)
    (cfg.brain_root / "important" / "index.md").write_text("x", encoding="utf-8")
    done = install(app, cfg, home, NOW)
    assert any("EDEADLK" in d and str(cfg.brain_root) in d for d in done)
    assert (home / ".claude" / "settings.json").exists()  # 설치는 실패하지 않는다


# --- 실제 설치에서 찾은 것: 같은 폴더가 동시에 만들어져도 init_brain이 실패하지 않는다 ---

def test_init_brain_twice_is_safe(tmp_path):
    root = tmp_path / "second-brain"
    init_brain(root)
    assert init_brain(root) == []


def test_init_brain_tolerates_folder_created_concurrently(tmp_path, monkeypatch):
    root = tmp_path / "second-brain"
    for d in BRAIN_DIRS:
        (root / d).mkdir(parents=True)
    # is_dir 확인 때는 없었는데 mkdir 때는 다른 쪽(iCloud 등)이 이미 만든 상황: 경로마다 첫 확인만 "없음"
    seen = set()

    def racy_is_dir(self):
        if self.parent in (root, root / "archive") and self not in seen:
            seen.add(self)
            return False
        return os.path.isdir(str(self))
    monkeypatch.setattr(Path, "is_dir", racy_is_dir)
    init_brain(root)  # FileExistsError가 나면 실패


# --- PR #1 리뷰: 사전 점검 뒤 OSError가 나도 traceback 없이 알리고, 설정은 마지막에 쓴다 ---

def _deny(*a, **k):
    raise PermissionError(13, "Permission denied", "/denied")


def test_install_oserror_leaves_no_config(env, monkeypatch):
    import sb.install as inst
    app, home, cfg = env
    monkeypatch.setattr(inst, "link", _deny)
    with pytest.raises(PermissionError):
        install(app, cfg, home, NOW)
    assert not (home / ".second-brain" / "config.json").exists()


def test_install_settings_write_failure_leaves_no_config(env, monkeypatch):
    import sb.install as inst
    app, home, cfg = env
    real_write = inst.atomic_write_text

    def write(path, text):
        if Path(path).name == "settings.json":
            _deny()
        real_write(path, text)
    monkeypatch.setattr(inst, "atomic_write_text", write)
    with pytest.raises(PermissionError):
        install(app, cfg, home, NOW)
    assert not (home / ".second-brain" / "config.json").exists()


def test_cli_install_reports_oserror(tmp_path, monkeypatch, capsys):
    import sb.cli as cli
    import sb.install as inst
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (tmp_path / "cloud").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(inst, "link", _deny)
    code = cli._install(["--purpose", "personal", "--device", "macbook-air",
                         "--brain-root", str(tmp_path / "cloud" / "second-brain")])
    assert code == 1
    err = capsys.readouterr().err
    assert err.startswith("sb install: ") and "Permission denied" in err
    assert not (home / ".second-brain" / "config.json").exists()


# --- LaunchAgent와 봇 의존성 (2-0 Task 11) ---

def test_install_registers_routine_agent(env):
    import plistlib

    from conftest import LaunchctlRecorder
    app, home, cfg = env
    rec = LaunchctlRecorder()
    done = install(app, cfg, home, NOW, launchctl_run=rec)
    agents = home / "Library" / "LaunchAgents"
    plist = plistlib.loads((agents / "dev.second-brain.personal.routine.plist").read_bytes())
    assert plist["ProgramArguments"][-2:] == ["routine", "run"]
    assert not (agents / "dev.second-brain.personal.bot.plist").exists()
    assert any(l.startswith("LaunchAgent 등록: dev.second-brain.personal.routine") for l in done)
    assert [c[1] for c in rec.calls] == ["bootout", "bootstrap"]


def test_install_slack_adds_bot_agent(env):
    from conftest import LaunchctlRecorder
    app, home, cfg = env
    write_existing_config(home, cfg)  # messenger {"type": "slack"}
    rec = LaunchctlRecorder()
    install(app, cfg, home, NOW, launchctl_run=rec)
    agents = home / "Library" / "LaunchAgents"
    assert (agents / "dev.second-brain.personal.routine.plist").exists()
    assert (agents / "dev.second-brain.personal.bot.plist").exists()


def test_install_removes_bot_agent_without_slack(env):
    from conftest import LaunchctlRecorder
    app, home, cfg = env
    bot = home / "Library" / "LaunchAgents" / "dev.second-brain.personal.bot.plist"
    bot.parent.mkdir(parents=True)
    bot.write_text("x")
    rec = LaunchctlRecorder()
    done = install(app, cfg, home, NOW, launchctl_run=rec)
    assert not bot.exists() and "LaunchAgent 지움: dev.second-brain.personal.bot" in done


def test_install_failure_before_agents_leaves_launchd(env):
    from conftest import LaunchctlRecorder
    app, home, cfg = env
    (home / ".claude" / "settings.json").write_text("{", encoding="utf-8")
    rec = LaunchctlRecorder()
    with pytest.raises(InstallError):
        install(app, cfg, home, NOW, launchctl_run=rec)
    assert rec.calls == [] and not (home / "Library").exists()


def test_install_without_launcher_leaves_launchd(env, monkeypatch):
    """D91: sb-launcher를 만들지 못하면 LaunchAgent를 바꾸지 않는다(python을 바로 띄우는 job은 brain을 못 읽음).
    hook·링크·설정은 그대로 설치한다."""
    from conftest import FakeBuildTools, LaunchctlRecorder
    import sb.launchd
    monkeypatch.setattr(sb.launchd, "TOOL_RUN", FakeBuildTools(fail=["cc"]))
    app, home, cfg = env
    rec = LaunchctlRecorder()
    done = install(app, cfg, home, NOW, launchctl_run=rec)
    assert rec.calls == [] and not (home / "Library" / "LaunchAgents").exists()
    assert any("xcode-select --install" in l for l in done)
    assert (home / ".local" / "bin" / "sb").is_symlink() and (home / ".second-brain" / "config.json").exists()


def test_install_without_launcher_still_removes_bot(env, monkeypatch):
    """실행 파일이 없어도, slack이 아니면 있던 봇 LaunchAgent는 내린다(내리기에는 실행 파일이 필요 없다)."""
    from conftest import FakeBuildTools, LaunchctlRecorder
    import sb.launchd
    monkeypatch.setattr(sb.launchd, "TOOL_RUN", FakeBuildTools(fail=["cc"]))
    app, home, cfg = env
    bot = home / "Library" / "LaunchAgents" / "dev.second-brain.personal.bot.plist"
    bot.parent.mkdir(parents=True)
    bot.write_text("x")
    rec = LaunchctlRecorder()
    done = install(app, cfg, home, NOW, launchctl_run=rec)
    assert not bot.exists() and "LaunchAgent 지움: dev.second-brain.personal.bot" in done
    assert [c[1] for c in rec.calls] == ["bootout"]
    assert not (home / "Library" / "LaunchAgents" / "dev.second-brain.personal.routine.plist").exists()


def test_install_app_installs_pydeps(tmp_path, source_repo):
    r = run_install_app(tmp_path, source_repo)
    assert r.returncode == 0, r.stderr
    pip = (tmp_path / "pip.log").read_text()
    assert "-m pip install" in pip and "--require-hashes" in pip
    assert f"--target {tmp_path / 'home' / '.second-brain' / 'pydeps'}" in pip
    assert "LaunchAgent 등록: dev.second-brain.personal.routine" in r.stdout
    assert "bootstrap" in (tmp_path / "launchctl.log").read_text()
    assert "launchd 실행 파일 만듦" in r.stdout and "codesign" in (tmp_path / "build.log").read_text()


def test_install_app_pip_failure_warns_and_continues(tmp_path, source_repo):
    r = run_install_app(tmp_path, source_repo, pip_exit=1)
    assert r.returncode == 0, r.stderr
    assert "봇 의존성을 설치하지 못함" in r.stderr
    assert (tmp_path / "home" / ".local" / "bin" / "sb").is_symlink()


def test_requirements_pinned():
    text = (REPO / "requirements-bot.txt").read_text()
    assert "slack_sdk==3.48.0" in text and "--hash=sha256:" in text


def test_install_agent_uses_app_path(env):
    """리뷰 2-3: plist의 sb 경로는 install이 받은 app이다."""
    import plistlib

    from conftest import LaunchctlRecorder
    app, home, cfg = env
    install(app, cfg, home, NOW, launchctl_run=LaunchctlRecorder())
    plist = plistlib.loads((home / "Library/LaunchAgents/dev.second-brain.personal.routine.plist").read_bytes())
    assert plist["ProgramArguments"][:3] == [str(home / ".second-brain/bin/sb-launcher"), "/usr/bin/python3",
                                             str(app / "bin" / "sb")]



def test_install_again_relaunches_bot(env):
    """리뷰 3-1: install을 다시 돌리면 같은 plist여도 봇을 다시 띄운다(루틴은 그대로)."""
    from conftest import LaunchctlRecorder
    app, home, cfg = env
    cfg = Config(cfg.purpose, cfg.device, cfg.brain_root, {"type": "slack"})
    install(app, cfg, home, NOW, launchctl_run=LaunchctlRecorder())
    rec = LaunchctlRecorder()
    install(app, cfg, home, NOW, launchctl_run=rec)
    assert [c[1:3] for c in rec.calls if c[1] == "kickstart"] == [["kickstart", "-k"]]
    assert all("routine" not in c[-1] for c in rec.calls if c[1] in ("kickstart", "bootout"))


def test_install_works_adds_bot_agent(env):
    from conftest import LaunchctlRecorder
    app, home, cfg = env
    cfg = Config(cfg.purpose, cfg.device, cfg.brain_root,
                 {"type": "works", "base": "b", "channel": "c", "user": "u", "sender": "s"})
    install(app, cfg, home, NOW, launchctl_run=LaunchctlRecorder())
    assert (home / "Library" / "LaunchAgents" / "dev.second-brain.personal.bot.plist").exists()
