"""Compact coloured terminal logging for the bot processes.

One line per record: time, level, short module name, message. The level
gets a colour on a real terminal. Piped output stays plain, so files and
test captures hold no escape codes. Set ``NO_COLOR`` to turn colour off.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import TextIO

_LEVEL_COLORS = {
    logging.DEBUG: "36",
    logging.INFO: "32",
    logging.WARNING: "33",
    logging.ERROR: "31",
    logging.CRITICAL: "1;31",
}
_TIME_COLOR = "90"


def _short_name(name: str) -> str:
    short = name.rsplit(".", 1)[-1]
    if short == "__main__":
        return "main"
    return short or "root"


def use_color(stream: TextIO) -> bool:
    """True when ``stream`` is a terminal that takes ANSI colour."""
    try:
        if not stream.isatty():
            return False
    except Exception:
        return False
    if os.environ.get("NO_COLOR"):
        return False
    return os.environ.get("TERM", "") != "dumb"


class CompactFormatter(logging.Formatter):
    """Time, padded level, short module name and message on one line."""

    def __init__(self, stream: TextIO | None = None) -> None:
        super().__init__(datefmt="%H:%M:%S")
        self._color = use_color(stream if stream is not None else sys.stderr)

    def format(self, record: logging.LogRecord) -> str:
        stamp = self.formatTime(record, self.datefmt)
        level = f"{record.levelname:<8}"
        if self._color:
            stamp = f"\033[{_TIME_COLOR}m{stamp}\033[0m"
            code = _LEVEL_COLORS.get(record.levelno, "0")
            level = f"\033[{code}m{level}\033[0m"
        text = f"{stamp} {level} {_short_name(record.name)} {record.getMessage()}"
        if record.exc_info is not None and record.exc_info[0] is not None:
            text += "\n" + self.formatException(record.exc_info)
        if record.stack_info:
            text += "\n" + self.formatStack(record.stack_info)
        return text


def configure(level: int = logging.INFO) -> logging.Handler:
    """Point the root logger at stderr with the compact formatter."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(CompactFormatter(sys.stderr))
    logging.basicConfig(level=level, handlers=[handler], force=True)
    return handler
