"""Tests for the stat reload check and the unknown key warning."""

import json
import logging
import os

import pytest

from core import config, shared_state


@pytest.fixture(autouse=True)
def restore_settings_file():
    """Restore config/settings.json after each test."""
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


def _use_tmp_settings(monkeypatch, tmp_path):
    """Point the config module at a temporary settings file."""
    settings = tmp_path / "settings.json"
    monkeypatch.setattr(config, "SETTINGS_PATH", settings)
    monkeypatch.setattr(config, "LEGACY_CONFIG_PATH", tmp_path / "config.json")
    return settings


def _write_prefix(settings, prefix):
    """Write one command prefix value to the settings file."""
    settings.write_text(
        json.dumps({"general": {"command_prefix": prefix}}),
        encoding="utf-8",
    )


def test_maybe_reload_notices_mtime_ns_change_with_same_size(monkeypatch, tmp_path):
    """A new mtime_ns value triggers a reload at the same size."""
    settings = _use_tmp_settings(monkeypatch, tmp_path)
    _write_prefix(settings, "%")
    config.reload()
    stamp = settings.stat()
    _write_prefix(settings, "?")
    os.utime(
        settings,
        ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000),
    )
    config._checked_at = 0.0
    config.maybe_reload()
    assert config.get("general.command_prefix") == "?"


def test_maybe_reload_notices_size_change_with_same_mtime_ns(monkeypatch, tmp_path):
    """A new size value triggers a reload at the same mtime_ns."""
    settings = _use_tmp_settings(monkeypatch, tmp_path)
    _write_prefix(settings, "%")
    config.reload()
    stamp = settings.stat()
    _write_prefix(settings, "%%%")
    os.utime(settings, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    config._checked_at = 0.0
    config.maybe_reload()
    assert config.get("general.command_prefix") == "%%%"


def test_maybe_reload_ignores_change_when_stat_is_unchanged(monkeypatch, tmp_path):
    """The stat check ignores a change with the same size and mtime_ns."""
    settings = _use_tmp_settings(monkeypatch, tmp_path)
    _write_prefix(settings, "%")
    config.reload()
    stamp = settings.stat()
    _write_prefix(settings, "?")
    os.utime(settings, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    config._checked_at = 0.0
    config.maybe_reload()
    assert config.get("general.command_prefix") == "%"


def test_maybe_reload_skips_file_read_when_stat_is_unchanged(monkeypatch, tmp_path):
    """The stat check reads no file content when the stat is unchanged."""
    settings = _use_tmp_settings(monkeypatch, tmp_path)
    _write_prefix(settings, "%")
    config.reload()
    calls = []

    def counting_read():
        calls.append(True)

    monkeypatch.setattr(config, "_read_file", counting_read)
    config._checked_at = 0.0
    config.maybe_reload()
    assert calls == []
    assert config._mtime_ns == settings.stat().st_mtime_ns
    assert config._size == settings.stat().st_size


@pytest.mark.asyncio
async def test_update_drops_unknown_key_and_logs_warning(caplog):
    """The update function drops an unknown key and logs the key name."""
    state = shared_state.get_state_sync()
    original_cycle = state.cycle
    try:
        with caplog.at_level(logging.WARNING, logger="core.shared_state"):
            await shared_state.update(definitely_unknown_key_xyz=1)
        assert not hasattr(state, "definitely_unknown_key_xyz")
        warnings = [record for record in caplog.records if record.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "definitely_unknown_key_xyz" in warnings[0].getMessage()
    finally:
        await shared_state.update(cycle=original_cycle)


@pytest.mark.asyncio
async def test_update_sets_known_key_without_warning(caplog):
    """The update function sets a known key and logs no warning."""
    state = shared_state.get_state_sync()
    original_cycle = state.cycle
    try:
        with caplog.at_level(logging.WARNING, logger="core.shared_state"):
            await shared_state.update(cycle=original_cycle + 1)
        assert state.cycle == original_cycle + 1
        assert caplog.records == []
    finally:
        await shared_state.update(cycle=original_cycle)
