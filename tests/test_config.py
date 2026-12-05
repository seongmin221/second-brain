from __future__ import annotations

from pathlib import Path

import pytest

from conftest import write_cfg
from sb.config import (Config, ConfigError, brain_available, inbox_file, load_config,
                       search_roots, usage_file)


def test_load_valid(tmp_path):
    p = write_cfg(tmp_path, purpose="work", device="macbook-pro", brain_root=str(tmp_path / "b"))
    cfg = load_config(p)
    assert (cfg.purpose, cfg.device, cfg.brain_root, cfg.messenger) == ("work", "macbook-pro", tmp_path / "b", None)


def test_tilde_expanded(tmp_path):
    cfg = load_config(write_cfg(tmp_path, brain_root="~/x"))
    assert cfg.brain_root == Path.home() / "x"


def test_rejects_unknown_purpose(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write_cfg(tmp_path, purpose="company"))


def test_rejects_bad_device(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write_cfg(tmp_path, device="Mac Mini"))


def test_missing_file_is_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.json")


def test_broken_json_is_config_error(tmp_path):
    p = tmp_path / "c.json"
    p.write_text("{", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(p)


def test_missing_brain_root_is_config_error(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write_cfg(tmp_path, brain_root=""))


def test_messenger_object_needs_type(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write_cfg(tmp_path, messenger={"channel": "x"}))


def test_messenger_with_type_ok(tmp_path):
    cfg = load_config(write_cfg(tmp_path, messenger={"type": "slack", "channel": "x"}))
    assert cfg.messenger == {"type": "slack", "channel": "x"}


def test_unknown_keys_ignored(tmp_path):
    cfg = load_config(write_cfg(tmp_path, future_key=1))
    assert cfg.purpose == "personal"


def test_paths(tmp_path):
    cfg = Config("personal", "macmini", tmp_path, None)
    assert usage_file(cfg) == tmp_path / "usage" / "personal-macmini.jsonl"
    assert inbox_file(cfg, "abc-1") == tmp_path / "inbox" / "abc-1.jsonl"


@pytest.mark.parametrize("bad", ["../x", "", "a/b", "a b"])
def test_inbox_file_rejects_bad_id(tmp_path, bad):
    with pytest.raises(ValueError):
        inbox_file(Config("personal", "m", tmp_path, None), bad)


def test_brain_unavailable_when_missing(tmp_path):
    assert brain_available(Config("personal", "m", tmp_path / "gone", None)) is False
    assert brain_available(Config("personal", "m", tmp_path, None)) is True


def test_search_roots_only_existing(tmp_path):
    (tmp_path / "base").mkdir()
    assert search_roots(Config("personal", "m", tmp_path, None)) == [tmp_path / "base"]


def test_relative_brain_root_rejected(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write_cfg(tmp_path, brain_root="second-brain"))


def test_trailing_newline_ids_rejected(tmp_path):
    from sb.config import valid_session_id
    assert not valid_session_id("abc\n")
    with pytest.raises(ConfigError):
        load_config(write_cfg(tmp_path, device="macbook\n"))
