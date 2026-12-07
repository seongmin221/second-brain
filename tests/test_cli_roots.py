from __future__ import annotations

from pathlib import Path

from conftest import write_cfg
from sb.cli import main

REPO = Path(__file__).resolve().parent.parent


def test_roots_lists_existing(tmp_path, capsys, monkeypatch):
    brain = tmp_path / "brain"
    (brain / "base").mkdir(parents=True)
    (brain / "projects").mkdir()
    (brain / "inbox").mkdir()
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path)))
    assert main(["roots"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [f"# brain: {brain} (personal)", str(brain / "base"), str(brain / "projects")]


def test_roots_no_config(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("SB_CONFIG", str(tmp_path / "none.json"))
    assert main(["roots"]) == 1
    assert "설정 파일이 없음" in capsys.readouterr().err


def test_roots_brain_missing(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path)))
    assert main(["roots"]) == 1
    assert "저장소가 없음" in capsys.readouterr().err


def test_skill_frontmatter():
    text = (REPO / "skill" / "second-brain" / "SKILL.md").read_text(encoding="utf-8")
    head = text.split("---")[1]
    assert "name: second-brain" in head and "description:" in head
    for rule in ("sb roots", "rg -i -l", "base/index.md", "Read 도구", "sb-note mark"):
        assert rule in text


def test_roots_stalled_mount_fails_fast(tmp_path, capsys, monkeypatch):
    """PR #1 리뷰: 멈춘 마운트에서 저장소 확인이 막혀도 sb roots는 budget 안에 끝난다."""
    import time

    import sb.cli as cli
    import sb.fetch as fetch
    import sb.session_start as ss
    brain = tmp_path / "brain"
    (brain / "base").mkdir(parents=True)
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path)))
    monkeypatch.setattr(ss, "_workers", [])
    monkeypatch.setattr(fetch, "FETCH_BUDGET", 0.1)
    real_is_dir = Path.is_dir

    def stalled(self):
        if self == brain:
            time.sleep(1.0)
        return real_is_dir(self)
    monkeypatch.setattr(Path, "is_dir", stalled)
    start = time.monotonic()
    assert cli._roots([]) == 1
    assert time.monotonic() - start < 0.8
    out = capsys.readouterr()
    assert out.out == "" and "확인하지 못함" in out.err and str(brain) in out.err


def test_roots_permission_error_no_traceback(tmp_path, capsys, monkeypatch):
    """PR #1 2차 리뷰: 3.9의 is_dir는 EACCES 등을 다시 낸다. traceback 대신 알리고 1로 끝낸다."""
    import sb.cli as cli
    import sb.session_start as ss
    brain = tmp_path / "brain"
    (brain / "base").mkdir(parents=True)
    monkeypatch.setenv("SB_CONFIG", str(write_cfg(tmp_path)))
    monkeypatch.setattr(ss, "_workers", [])
    real_is_dir = Path.is_dir

    def denied(self):
        if self == brain:
            raise PermissionError(13, "Permission denied", str(brain))
        return real_is_dir(self)
    monkeypatch.setattr(Path, "is_dir", denied)
    assert cli._roots([]) == 1
    out = capsys.readouterr()
    assert out.out == "" and "sb roots: 저장소를 확인하지 못함" in out.err
    assert "PermissionError" in out.err and str(brain) in out.err


def test_install_exits_if_reads_pending(monkeypatch):
    """PR #1 2차 리뷰: install 끝의 refresh_longterm_cache가 읽기 스레드를 남길 수 있다. roots처럼 기다리지 않는다."""
    import sb.cli as cli
    seen = []
    monkeypatch.setattr(cli, "_install", lambda args: 0)
    monkeypatch.setattr(cli, "_exit_if_reads_pending", seen.append)
    assert cli.main(["install"]) == 0
    assert seen == [0]
