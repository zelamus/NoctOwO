"""Config API tests and a check for the Config nav link in the dashboard page."""

import pytest

from cogs import dashboard
from core import config


@pytest.fixture(autouse=True)
def restore_config_file():
    """Restore config/settings.json after each test so no state leaks."""
    path = config.CONFIG_PATH
    existed = path.exists()
    original = path.read_bytes() if existed else None
    config.reload()
    yield
    if existed:
        path.write_bytes(original)
    else:
        path.unlink(missing_ok=True)
    config.reload()


class TestConfigSchema:
    def test_schema_covers_every_default_path(self):
        """Every declared field resolves in the live config; no path repeats."""
        paths = [field["path"] for field in config.schema()]
        assert len(paths) == len(set(paths))
        assert len(paths) >= 100
        snapshot = config.snapshot()
        for path in paths:
            node = snapshot
            for part in path.split("."):
                assert isinstance(node, dict), path
                assert part in node, path
                node = node[part]

    def test_every_field_has_expected_keys(self):
        expected = {
            "path", "type", "default", "label", "help",
            "section", "read_only", "hidden",
        }
        for field in config.schema():
            assert expected.issubset(field.keys()), field.get("path")

    def test_schema_types_are_supported(self):
        allowed = {
            "bool", "int", "float", "str", "int_list", "str_list",
            "pair_int", "pair_float", "extras", "choice", "json",
        }
        for field in config.schema():
            assert field["type"] in allowed, field["path"]
    def test_every_field_declares_its_restart_flag(self):
        """The Settings badge reads a flag, never the help prose."""
        for field in config.schema():
            assert isinstance(field["restart"], bool), field["path"]

    def test_every_schema_section_has_a_sidebar_group(self):
        """Every section lands in a named sidebar group, never Other."""
        import importlib
        import re

        for name in (
            "cogs.autoenhance",
            "cogs.customcommands",
            "cogs.economy",
            "cogs.gambling",
            "cogs.level",
            "cogs.watchdog",
            "webui.schedule",
            "webui.welcome",
            "webui.auth",
        ):
            importlib.import_module(name)
        match = re.search(r"const GROUPS = \[(.*?)\];", dashboard.CONFIG_PAGE, re.S)
        assert match, "sidebar groups not found in the config page"
        named = set(re.findall(r"'([^']+)'", match.group(1)))
        sections = {field["section"] for field in config.schema()}
        assert sections <= named, sections - named

    def test_dependent_map_only_names_real_fields(self):
        """Every DEPENDENTS master and dependent exists in the schema."""
        import importlib
        import re

        for name in (
            "cogs.customcommands",
            "cogs.economy",
            "cogs.gambling",
            "cogs.level",
            "webui.schedule",
        ):
            importlib.import_module(name)
        match = re.search(r"const DEPENDENTS=\{(.*?)\n\};", dashboard.CONFIG_PAGE, re.S)
        assert match, "DEPENDENTS map not found in the config page"
        named = set(re.findall(r"'([a-z_]+\.[a-z_]+)'", match.group(1)))
        paths = {field["path"] for field in config.schema()}
        paths |= {field["path"] for field in config.FIELDS}
        assert named <= paths, named - paths

    def test_safety_fields_are_read_only(self):
        safety = [f for f in config.schema() if f["section"] == "Safety"]
        assert safety
        writable = {"safety.exit_on_captcha"}
        for field in safety:
            if field["path"] in writable:
                assert not field["read_only"]
            else:
                assert field["read_only"], field["path"]


class TestConfigApplyPatch:
    def test_unknown_path_is_rejected(self):
        with pytest.raises(ValueError):
            config.apply_patch({"does.not.exist": 1})

    def test_read_only_path_is_rejected(self):
        with pytest.raises(ValueError):
            config.apply_patch({"safety.listener_lock": False})

    def test_out_of_range_int_is_rejected(self):
        with pytest.raises(ValueError):
            config.apply_patch({"dashboard.port": 99999})

    def test_malformed_list_is_rejected(self):
        with pytest.raises(ValueError):
            config.apply_patch({"gems.numbers": "not-a-json-array"})

    def test_valid_patch_is_written_and_read_back(self):
        changed = config.apply_patch({"general.command_prefix": "?"})
        assert changed == ["general.command_prefix"]
        config.reload()
        assert config.get("general.command_prefix") == "?"
        assert config.snapshot()["general"]["command_prefix"] == "?"


class TestConfigNavLink:
    def test_status_page_has_config_nav_link(self):
        served = dashboard._render_page(dashboard.HTML_PAGE, admin_open=True)
        assert '<nav id="nav">' in served
        assert 'href="/config"' in served
        assert ">Settings</a>" in served
        assert "nav-config" not in served
        closed = dashboard._render_page(dashboard.HTML_PAGE)
        assert 'href="/config"' not in closed

    def test_config_page_shares_styling_and_secrets_note(self):
        served = dashboard._render_page(dashboard.CONFIG_PAGE)
        assert "var(--canvas)" in served
        assert 'href="/"' in served
        assert "Tokens and account keys live in" in served
        assert "never here." in served

    def test_refresh_interval_is_applied(self):
        patched = dashboard._render_page(dashboard.HTML_PAGE)
        expected = int(config.get("dashboard.refresh_secs", 5)) * 1000
        assert "__REFRESH_MS__" not in patched
        assert f"setInterval(poll,{expected})" in patched
