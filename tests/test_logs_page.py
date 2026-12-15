"""Logs page: the ETag revalidation on GET /api/logs."""

import json
import logging

import pytest

import webui.logs as logs_page


class _Request:
    def __init__(self, query=None, headers=None):
        self.query = {} if query is None else query
        self.headers = {} if headers is None else headers


def _record(text):
    return logging.LogRecord("owo", logging.INFO, __file__, 1, text, None, None)


@pytest.mark.asyncio
async def test_logs_route_answers_304_for_a_known_etag(monkeypatch):
    """A poll with the last ETag costs a header, not the whole body."""
    handler = logs_page.RingBuffer()
    handler.emit(_record("hunt cycle done"))
    monkeypatch.setattr(logs_page, "_HANDLER", handler)

    first = await logs_page.handle_logs(_Request(query={"lines": "10"}))
    etag = first.headers["ETag"]
    assert first.status == 200
    assert json.loads(first.text)["etag"] == etag

    second = await logs_page.handle_logs(
        _Request(query={"lines": "10"}, headers={"If-None-Match": etag})
    )
    assert second.status == 304
    assert second.headers["ETag"] == etag
    assert not second.text


def test_logs_script_revalidates_and_skips_a_304():
    """The page sends the ETag back and treats 304 as no change."""
    assert "If-None-Match" in logs_page._SCRIPT
    assert "e.status === 304" in logs_page._SCRIPT


def test_logs_script_sticks_to_bottom_only_near_it():
    assert "scrollHeight - pane.scrollTop - pane.clientHeight <= 40" in (
        logs_page._SCRIPT
    )
    assert "pane.scrollTop = prevTop" in logs_page._SCRIPT


def test_logs_script_queues_a_refresh_while_busy():
    assert "refreshQueued = true" in logs_page._SCRIPT
    assert "await refresh()" in logs_page._SCRIPT


def test_logs_script_shows_matching_and_buffered_totals():
    assert "matching" in logs_page._SCRIPT
    assert "buffered" in logs_page._SCRIPT
    assert "in shown lines" in logs_page._BODY
