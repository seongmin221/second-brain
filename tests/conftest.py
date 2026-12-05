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
