from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sb import waits
from sb.config import Config

KST = timezone(timedelta(hours=9))
T0 = datetime(2026, 12, 7, 10, 0, tzinfo=KST)


def _cfg(tmp_path):
    return Config("personal", "mac-mini-seongmin", tmp_path / "brain", None)


def test_waited_counts_only_observed_time(tmp_path):
    """관찰 사이 틈은 GAP까지만 센다. 5분마다 보면 DEADLINE에서 정확히 overdue가 된다."""
    cfg, home = _cfg(tmp_path), tmp_path / "sbh"
    steps = waits.DEADLINE // 300
    for i in range(steps):
        assert not waits.observe(cfg, "k", T0 + timedelta(minutes=5 * i), "r", sb_home=home).overdue
    assert waits.observe(cfg, "k", T0 + timedelta(minutes=5 * steps), "r", sb_home=home).overdue
    w = waits.observe(cfg, "j", T0, "r", sb_home=home)
    w = waits.observe(cfg, "j", T0 + timedelta(days=3), "r", sb_home=home)  # 잠자기
    assert w.waited == waits.GAP and not w.overdue


def test_ident_change_restarts(tmp_path):
    cfg, home = _cfg(tmp_path), tmp_path / "sbh"
    waits.observe(cfg, "k", T0, "r", sb_home=home, ident="a")
    assert waits.observe(cfg, "k", T0 + timedelta(minutes=5), "r", sb_home=home, ident="a").waited == 300
    assert waits.observe(cfg, "k", T0 + timedelta(minutes=10), "r", sb_home=home, ident="b").waited == 0


def test_clock_going_back_and_broken_file(tmp_path):
    cfg, home = _cfg(tmp_path), tmp_path / "sbh"
    waits.observe(cfg, "k", T0, "r", sb_home=home)
    assert waits.observe(cfg, "k", T0 - timedelta(hours=1), "r", sb_home=home).waited == 0
    (home / "state" / "personal" / "waits" / "k.json").write_text("{깨짐")
    assert waits.peek(cfg, "k", sb_home=home) is None
    assert waits.observe(cfg, "k", T0, "r", sb_home=home).waited == 0  # 깨진 기록은 새 기다림으로


def test_clear_and_all(tmp_path):
    cfg, home = _cfg(tmp_path), tmp_path / "sbh"
    assert waits.all_waits(cfg, sb_home=home) == []
    for k in ("a", "b", "c"):
        waits.observe(cfg, k, T0, k, sb_home=home)
    waits.clear(cfg, ["a", "zz"], sb_home=home)
    assert [w.key for w in waits.all_waits(cfg, sb_home=home)] == ["b", "c"]
