"""Tests for config value coercion and patch reporting."""

import json
import os
import time

import pytest

from core import config


@pytest.fixture(autouse=True)
def restore_settings_file():
    """Restore config/settings.json after each test so no state leaks."""
    path = config.SETTINGS_PATH
    existed = path.exists()
    original = path.read_bytes() if existed else None
    config.reload()
    yield
    if existed:
        path.write_bytes(original)
    else:
        path.unlink(missing_ok=True)
    config.reload()


def test_pair_field_error_names_the_field_and_the_rule():
    """A bad pair value raises a clean message, not int()'s own text."""
    with pytest.raises(ValueError) as excinfo:
        config.apply_patch({"hunting.autohunt_buffer_secs": [1, "soon"]})
    message = str(excinfo.value)
    assert message == "Autohunt buffer (s): expected two whole numbers"
    assert "invalid literal" not in message

    with pytest.raises(ValueError) as excinfo:
        config.apply_patch({"pray.gap_secs": [1.0, "soon"]})
    message = str(excinfo.value)
    assert message == "Prayer gap (s): expected two numbers"
    assert "could not convert" not in message


def test_int_list_caps_the_item_count(monkeypatch, tmp_path):
    """500 items are accepted and 501 are rejected with a clear message."""
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "settings.json")
    config.reload()

    assert config.apply_patch({"gems.numbers": list(range(500))}) == [
        "gems.numbers"
    ]

    with pytest.raises(ValueError, match="maximum 500 items"):
        config.apply_patch({"gems.numbers": list(range(501))})

    config.reload()
    assert len(config.get("gems.numbers")) == 500


def test_patch_reports_only_real_changes(monkeypatch):
    """An unchanged value is not reported and does not rewrite the file."""
    assert config.apply_patch({"general.command_prefix": "!!"}) == [
        "general.command_prefix"
    ]

    replaced: list = []
    real_replace = os.replace

    def counting_replace(src, dst):
        replaced.append(dst)
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", counting_replace)

    assert config.apply_patch({"general.command_prefix": "!!"}) == []
    assert replaced == []

    unchanged = config.get("dashboard.refresh_secs")
    assert config.apply_patch({
        "general.command_prefix": "!!!",
        "dashboard.refresh_secs": unchanged,
    }) == ["general.command_prefix"]
    assert len(replaced) == 1

def test_a_patch_is_visible_to_the_next_read():
    """A caller that reads right after the write must see the new value."""
    assert config.apply_patch({"general.command_prefix": "~"}) == [
        "general.command_prefix"
    ]
    assert config.get("general.command_prefix") == "~"


def test_a_string_setting_rejects_a_control_character(monkeypatch, tmp_path):
    """A newline in a command target would split one message into two."""
    monkeypatch.setattr(config, "SETTINGS_PATH", tmp_path / "settings.json")
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "settings.json")
    config.reload()

    with pytest.raises(ValueError, match="control characters"):
        config.apply_patch({"quests.action_target": "friend\nw give other 1"})

    assert "w give other" not in str(config.get("quests.action_target"))


def test_int_fields_reject_bool_and_non_integral_floats():
    """Bool and 1.5 are not whole numbers. Integral floats are accepted."""
    field = config.FIELD_BY_PATH["general.startup_delay_secs"]
    with pytest.raises(ValueError, match="whole number"):
        config._coerce(field, True)
    with pytest.raises(ValueError, match="whole number"):
        config._coerce(field, 1.5)
    assert config._coerce(field, 2.0) == 2


def test_list_fields_reject_negative_and_non_integral_values():
    """Negative gaps and gem numbers are rejected."""
    with pytest.raises(ValueError):
        config._coerce(config.FIELD_BY_PATH["gems.numbers"], [-1])
    with pytest.raises(ValueError):
        config._coerce(config.FIELD_BY_PATH["hunting.wh_wb_gaps_ms"], [1.5])
    with pytest.raises(ValueError):
        config._coerce(config.FIELD_BY_PATH["inventory.cash_check_cycles"], [-1, 5])
    with pytest.raises(ValueError):
        config._coerce(config.FIELD_BY_PATH["inventory.cash_check_cycles"], [True, 5])


def test_extra_commands_validate_name_and_chance():
    """Chance must be finite and in [0, 1]. Names must be clean."""
    field = config.FIELD_BY_PATH["hunting.extra_commands"]
    for bad in (
        [["ww", 1.5]],
        [["ww", -0.1]],
        [["ww", float("inf")]],
        [["", 0.1]],
        [["w\nx", 0.1]],
        [["ww", True]],
    ):
        with pytest.raises(ValueError):
            config._coerce(field, bad)
    assert config._coerce(field, [["w zoo", 0.03]]) == [["w zoo", 0.03]]


def test_reload_falls_back_per_bad_field(monkeypatch, tmp_path):
    """One bad file value does not discard the good values."""
    settings = tmp_path / "settings.json"
    settings.write_text(
        json.dumps({
            "general": {"startup_delay_secs": True, "command_prefix": "%"},
            "gems": {"numbers": [-1]},
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "SETTINGS_PATH", settings)
    monkeypatch.setattr(config, "LEGACY_CONFIG_PATH", tmp_path / "config.json")
    config.reload()
    assert config.get("general.command_prefix") == "%"
    assert config.get("general.startup_delay_secs") == 2
    assert config.get("gems.numbers") == [1, 3, 4]


def test_reload_resets_to_defaults_when_settings_disappear(monkeypatch, tmp_path):
    """Deleting settings.json restores the defaults."""
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_PATH", settings)
    monkeypatch.setattr(config, "LEGACY_CONFIG_PATH", tmp_path / "config.json")
    settings.write_text(
        json.dumps({"general": {"command_prefix": "%"}}), encoding="utf-8"
    )
    config.reload()
    assert config.get("general.command_prefix") == "%"
    settings.unlink()
    config.reload()
    assert config.get("general.command_prefix") == "!"


def test_maybe_reload_notices_same_mtime_edit(monkeypatch, tmp_path):
    """A same-second edit with a new size and hash is reloaded."""
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_PATH", settings)
    monkeypatch.setattr(config, "LEGACY_CONFIG_PATH", tmp_path / "config.json")
    settings.write_text(
        json.dumps({"general": {"command_prefix": "%"}}), encoding="utf-8"
    )
    config.reload()
    stamp = settings.stat()
    settings.write_text(
        json.dumps({"general": {"command_prefix": "%%%"}}), encoding="utf-8"
    )
    os.utime(settings, (stamp.st_atime, stamp.st_mtime))
    config._checked_at = 0.0
    config.maybe_reload()
    assert config.get("general.command_prefix") == "%%%"
    assert time.monotonic() >= 0
