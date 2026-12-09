from __future__ import annotations

import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "hooks"


def load_fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def read_lines(path: Path) -> list:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


def write_cfg(dir_: Path, **values) -> Path:
    data = {"version": 1, "purpose": "personal", "device": "macbook-air",
            "brain_root": str(dir_ / "brain"), "messenger": None}
    data.update(values)
    p = dir_ / "config.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_sb_home(tmp_path, monkeypatch):
    """세션 시작 사본(cache)이 실제 ~/.second-brain에 쓰이지 않게 한다."""
    import sb.session_start
    home = tmp_path / "sbhome"
    monkeypatch.setattr(sb.session_start, "SB_HOME", home)
    return home


class LaunchctlRecorder:
    """진짜 launchctl을 부르지 않게 바꿔 끼우는 대역. 부른 argv를 모은다."""

    def __init__(self, returncode=0):
        self.calls = []
        self.returncode = returncode

    def __call__(self, argv, **kw):
        from types import SimpleNamespace
        self.calls.append(list(argv))
        return SimpleNamespace(returncode=self.returncode, stdout="", stderr="")


class FakeBuildTools:
    """진짜 cc·codesign을 부르지 않는 대역. cc는 -o 파일을 실행 파일로 만든다. fail에 든 도구는 실패한다."""

    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)

    def __call__(self, argv, **kw):
        import os
        from types import SimpleNamespace
        self.calls.append(list(argv))
        if argv[0] in self.fail:
            return SimpleNamespace(returncode=1, stdout="", stderr=f"{argv[0]} 실패")
        if argv[0] == "cc":
            out = argv[argv.index("-o") + 1]
            with open(out, "w") as f:
                f.write("#!/bin/sh\nexec \"$@\"\n")
            os.chmod(out, 0o755)
        return SimpleNamespace(returncode=0, stdout="", stderr="")


@pytest.fixture(autouse=True)
def _no_real_launchctl(tmp_path, monkeypatch):
    """hook·설치 테스트가 진짜 launchctl과 ~/.second-brain/state에 닿지 않게 한다."""
    import sb.launchd
    run, popen = LaunchctlRecorder(), LaunchctlRecorder()
    monkeypatch.setattr(sb.launchd, "RUN", run)
    monkeypatch.setattr(sb.launchd, "POPEN", popen)
    monkeypatch.setattr(sb.launchd, "TOOL_RUN", FakeBuildTools())
    monkeypatch.setattr(sb.launchd, "SB_HOME", tmp_path / "sbhome")
    import sb.lock
    monkeypatch.setattr(sb.lock, "SB_HOME", tmp_path / "sbhome")  # 같은 기기 lock(flock) 파일
    return run, popen


@pytest.fixture(autouse=True)
def _reset_stop():
    """멈춤 표시(sb.stop)는 프로세스 전역이므로 테스트마다 지운다."""
    import sb.stop
    sb.stop.reset()
    yield
    sb.stop.reset()
