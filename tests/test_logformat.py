"""core/logformat.py — compact terminal lines, colour only on a terminal."""

import io
import logging
import re

from core import logformat


class _Tty(io.StringIO):
    def isatty(self):
        return True


def _record(level, name="cogs.autoquest", message="hunt cycle done"):
    return logging.LogRecord(name, level, __file__, 1, message, None, None)


def test_plain_line_is_time_level_short_name_message():
    formatter = logformat.CompactFormatter(io.StringIO())
    line = formatter.format(_record(logging.INFO))
    assert re.fullmatch(r"\d\d:\d\d:\d\d INFO +autoquest hunt cycle done", line)
    assert "\033" not in line


def test_main_module_shortens_to_main():
    formatter = logformat.CompactFormatter(io.StringIO())
    line = formatter.format(_record(logging.WARNING, name="__main__", message="careful"))
    assert " WARNING  main careful" in line


def test_terminal_line_carries_level_colours():
    formatter = logformat.CompactFormatter(_Tty())
    cases = [
        (logging.DEBUG, "36"),
        (logging.INFO, "32"),
        (logging.WARNING, "33"),
        (logging.ERROR, "31"),
        (logging.CRITICAL, "1;31"),
    ]
    for level, code in cases:
        line = formatter.format(_record(level))
        assert f"\033[{code}m" in line
        assert "\033[90m" in line
        plain = re.sub(r"\033\[[0-9;]*m", "", line)
        assert f" {logging.getLevelName(level):<8} autoquest hunt cycle done" in plain


def test_no_color_env_turns_colour_off(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    formatter = logformat.CompactFormatter(_Tty())
    line = formatter.format(_record(logging.ERROR))
    assert "\033" not in line


def test_dumb_term_turns_colour_off(monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.delenv("NO_COLOR", raising=False)
    formatter = logformat.CompactFormatter(_Tty())
    line = formatter.format(_record(logging.ERROR))
    assert "\033" not in line


def test_exception_text_stays_attached():
    formatter = logformat.CompactFormatter(io.StringIO())
    record = _record(logging.ERROR, message="summary failed")
    try:
        raise ValueError("boom")
    except ValueError:
        record.exc_info = __import__("sys").exc_info()
    line = formatter.format(record)
    assert "summary failed" in line
    assert "ValueError: boom" in line
