"""Tests for the shared page poll helper."""

import importlib
from pathlib import Path

import pytest

from webui import shell

REFRESH_CALL = "window.pollEvery(refresh, __REFRESH_MS__)"
SECRETS_CALL = "window.pollEvery(refresh, 5000)"

PAGES = {
    "webui.giveaway": REFRESH_CALL,
    "webui.gambling": REFRESH_CALL,
    "webui.accounts": SECRETS_CALL,
}


def test_shell_defines_poll_every_with_default_5000():
    assert "window.pollEvery = function pollEvery(fn, ms)" in shell.HELPERS_JS
    assert "? 5000 : Number(ms)" in shell.HELPERS_JS
    assert "return setInterval(fn, delay)" in shell.HELPERS_JS


def test_shell_document_contains_poll_every():
    document = shell.page_doc("Poll", "", "", "", chrome=False)
    assert "window.pollEvery = function pollEvery(fn, ms)" in document
    assert "return setInterval(fn, delay)" in document


@pytest.mark.parametrize(("module_name", "expected_call"), PAGES.items())
def test_migrated_page_uses_poll_every(module_name, expected_call):
    page = importlib.import_module(module_name)
    assert expected_call in page._SCRIPT
    assert "setInterval(refresh" not in page._SCRIPT


def test_migrated_pages_keep_refresh_call_count():
    for module_name, expected_call in PAGES.items():
        page = importlib.import_module(module_name)
        assert page._SCRIPT.count("window.pollEvery(refresh") == 1
        assert page._SCRIPT.count(expected_call) == 1


def test_no_page_uses_window_refresh_placeholder():
    webui_dir = Path(__file__).resolve().parent.parent / "webui"
    for module_path in sorted(webui_dir.glob("*.py")):
        assert "window.__REFRESH_MS__" not in module_path.read_text(
            encoding="utf-8"
        ), module_path.name
