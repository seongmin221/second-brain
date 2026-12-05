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
