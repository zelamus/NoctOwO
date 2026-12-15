"""Tests for P14: the safe updater and the Maintenance page.

No test runs git and no test touches the network.  ``updater.git`` is
replaced with a table of canned replies.
"""

import json

import pytest

import webui
import webui.updater as page
from cogs import updater

HEAD = "a" * 40


class FakeRequest:
    """Minimal request object for a direct handler call."""

    def __init__(self, payload=None):
        self.payload = payload or {}

    async def json(self):
        return self.payload


def make_git(outputs, default=(0, "")):
    """Return a fake ``updater.git`` and the list of calls it records."""
    calls = []

    def fake(*args):
        calls.append(tuple(args))
        return outputs.get(tuple(args), default)

    return fake, calls


def repo_outputs(
    *,
    porcelain="",
    behind="2",
    branch="main",
    upstream="origin/main",
):
    """Return canned git replies for a readable checkout."""
    return {
        ("rev-parse", "--abbrev-ref", "HEAD"): (0, branch + "\n"),
        ("rev-parse", "HEAD"): (0, HEAD + "\n"),
        ("status", "--porcelain"): (0, porcelain),
        (
            "rev-parse",
            "--abbrev-ref",
            "--symbolic-full-name",
            "@{u}",
        ): (0, upstream + "\n"),
        ("rev-list", "--count", "HEAD..@{u}"): (0, str(behind) + "\n"),
    }


@pytest.fixture
def stub_git(monkeypatch):
    """Install a fake git and return the recorded call list."""

    def install(outputs, default=(0, "")):
        fake, calls = make_git(outputs, default)
        monkeypatch.setattr(updater, "git", fake)
        return calls

    return install




def test_status_marks_a_dirty_tree(stub_git):
    stub_git(repo_outputs(porcelain=" M main.py\n?? webui/updater.py\n"))

    state = updater.status()

    assert state.dirty is True
    assert state.branch == "main"
    assert state.current == HEAD
    assert state.behind == 2
    assert state.remote == "origin/main"
    assert state.last_error == ""
    assert state.available is True


def test_status_marks_a_clean_tree(stub_git):
    stub_git(repo_outputs(porcelain=""))

    state = updater.status()

    assert state.dirty is False
    assert state.last_error == ""
    assert state.available is True


def test_status_falls_back_to_origin_main(stub_git):
    outputs = repo_outputs(behind="1")
    outputs[
        ("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    ] = (128, "fatal: no upstream configured\n")
    outputs[("rev-list", "--count", "HEAD..@{u}")] = (
        128,
        "fatal: no upstream configured\n",
    )
    outputs[("rev-list", "--count", "HEAD..origin/main")] = (0, "4\n")
    stub_git(outputs)

    state = updater.status()

    assert state.remote == "origin/main"
    assert state.behind == 4
    assert state.available is True


def test_status_reports_a_missing_git(stub_git):
    stub_git({}, default=(127, "git is not installed or not on PATH"))

    state = updater.status()

    assert state.available is False
    assert "git" in state.last_error
    assert state.current == ""




def test_status_does_not_claim_a_remote_fetch(stub_git):
    stub_git(repo_outputs())

    state = updater.status()

    assert state.fetched_at == 0.0
    assert state.last_check > 0


def test_check_remote_sets_fetched_at(stub_git):
    stub_git(repo_outputs())

    state = updater.check_remote()

    assert state.fetched_at > 0


def test_page_labels_local_and_remote_read_times():
    assert "Local read:" in page._SCRIPT
    assert "Remote read:" in page._SCRIPT
    assert "data.fetched_at" in page._SCRIPT


def test_apply_does_not_refresh_after_a_failed_apply():
    assert "let applied = false;" in page._SCRIPT
    assert "if(applied) await refresh();" in page._SCRIPT


def test_check_remote_records_a_fetch_failure(stub_git):
    outputs = repo_outputs()
    outputs[("fetch", "--quiet")] = (128, "fatal: could not read from remote\n")
    stub_git(outputs)

    state = updater.check_remote()

    assert state.available is False
    assert "remote" in state.last_error
    assert state.behind == 2




def test_plan_refuses_a_dirty_tree(stub_git):
    stub_git(repo_outputs(porcelain=" M main.py\n", behind="3"))

    result = updater.plan()

    assert result["can_update"] is False
    assert result["dirty"] is True
    assert result["behind"] == 3
    assert "uncommitted" in result["reason"]


def test_plan_refuses_when_up_to_date(stub_git):
    stub_git(repo_outputs(porcelain="", behind="0"))

    result = updater.plan()

    assert result["can_update"] is False
    assert result["behind"] == 0
    assert "up to date" in result["reason"]


def test_plan_allows_a_clean_tree_behind(stub_git):
    stub_git(repo_outputs(porcelain="", behind="3"))

    result = updater.plan()

    assert result["can_update"] is True
    assert result["behind"] == 3
    assert result["dirty"] is False
    assert "3 commit" in result["reason"]


def test_plan_refuses_when_git_is_missing(stub_git):
    stub_git({}, default=(127, "git is not installed or not on PATH"))

    result = updater.plan()

    assert result["can_update"] is False
    assert "git" in result["reason"]




def test_apply_refuses_and_never_pulls(stub_git):
    calls = stub_git(repo_outputs(porcelain=" M main.py\n", behind="3"))

    result = updater.apply()

    assert result["ok"] is False
    assert result["refused"] is True
    assert "uncommitted" in result["reason"]
    assert not any(call and call[0] == "pull" for call in calls)


def test_apply_refuses_when_up_to_date(stub_git):
    calls = stub_git(repo_outputs(behind="0"))

    result = updater.apply()

    assert result["ok"] is False
    assert result["refused"] is True
    assert not any(call and call[0] == "pull" for call in calls)


def test_apply_pulls_a_clean_tree(stub_git):
    calls = stub_git(repo_outputs(porcelain="", behind="2"))

    result = updater.apply()

    assert result["ok"] is True
    assert result["refused"] is False
    assert result["before"] == HEAD
    assert result["after"] == HEAD
    assert ("pull", "--ff-only") in calls
    assert not any(call and call[0] == "reset" for call in calls)


def test_apply_reports_a_pull_failure(stub_git):
    outputs = repo_outputs(porcelain="", behind="2")
    outputs[("pull", "--ff-only")] = (1, "fatal: not possible to fast-forward\n")
    stub_git(outputs)

    result = updater.apply()

    assert result["ok"] is False
    assert result["refused"] is False
    assert "fast-forward" in result["reason"]




def test_version_reads_the_short_head_and_date(stub_git):
    stub_git({
        ("rev-parse", "--short", "HEAD"): (0, "abc1234\n"),
        ("log", "-1", "--format=%cs"): (0, "2026-11-29\n"),
    })

    assert updater.version() == "abc1234 (2026-11-29)"


def test_version_survives_a_missing_git(stub_git):
    stub_git({}, default=(127, "git is not installed"))

    assert updater.version() == "unknown"




@pytest.mark.asyncio
async def test_status_route_returns_status_and_version(monkeypatch):
    state = updater.UpdateState(
        current=HEAD,
        behind=1,
        dirty=False,
        branch="main",
        remote="origin/main",
        last_check=1000.0,
        last_error="",
        available=True,
    )
    monkeypatch.setattr(updater, "status", lambda: state)
    monkeypatch.setattr(
        updater,
        "plan",
        lambda current=None: {
            "can_update": True,
            "reason": "1 commit(s) behind origin/main",
            "behind": 1,
            "dirty": False,
        },
    )
    monkeypatch.setattr(updater, "version", lambda: "abc1234 (2026-11-29)")

    response = await page.handle_status(FakeRequest())
    data = json.loads(response.text)

    assert response.status == 200
    assert data["version"] == "abc1234 (2026-11-29)"
    assert data["branch"] == "main"
    assert data["behind"] == 1
    assert data["plan"]["can_update"] is True


@pytest.mark.asyncio
async def test_apply_route_returns_409_on_refusal(monkeypatch):
    reason = "working tree has uncommitted changes"
    monkeypatch.setattr(
        updater,
        "apply",
        lambda: {
            "ok": False,
            "refused": True,
            "reason": reason,
            "before": "",
            "after": "",
        },
    )

    response = await page.handle_apply(FakeRequest())
    data = json.loads(response.text)

    assert response.status == 409
    assert data["error"] == reason
    assert data["refused"] is True


@pytest.mark.asyncio
async def test_apply_route_returns_200_on_success(monkeypatch):
    monkeypatch.setattr(
        updater,
        "apply",
        lambda: {
            "ok": True,
            "refused": False,
            "reason": "updated",
            "before": "a" * 40,
            "after": "b" * 40,
        },
    )

    response = await page.handle_apply(FakeRequest())
    data = json.loads(response.text)

    assert response.status == 200
    assert data["ok"] is True
    assert data["after"] == "b" * 40


@pytest.mark.asyncio
async def test_restart_route_without_a_channel():
    response = await page.handle_restart(FakeRequest(), dashboard=None)
    data = json.loads(response.text)

    assert response.status == 200
    assert data == {"ok": True, "detail": "no channel"}


@pytest.mark.asyncio
async def test_restart_route_sends_w_restart():
    class FakeChannel:
        def __init__(self):
            self.sent = []

        async def send(self, text):
            self.sent.append(text)

    class FakeDashboard:
        def __init__(self):
            self._channel = FakeChannel()

    dashboard = FakeDashboard()

    response = await page.handle_restart(FakeRequest(), dashboard=dashboard)
    data = json.loads(response.text)

    assert response.status == 200
    assert data["detail"] == "restart sent"
    assert dashboard._channel.sent == ["w restart"]


def test_register_adds_the_page_and_guarded_routes(monkeypatch):
    monkeypatch.setattr(webui, "_PAGES", {})
    routes = []

    class Router:
        def add_get(self, path, handler):
            routes.append(("GET", path))

        def add_post(self, path, handler):
            routes.append(("POST", path))

    class FakeApp:
        router = Router()

    class FakeDashboard:
        def guard(self, handler):
            return handler

    page.register(FakeApp(), FakeDashboard())

    registered = webui.pages(admin_open=True)
    assert [item.slug for item in registered] == ["maintenance"]
    assert registered[0].title == "Maintenance"
    assert registered[0].nav == "Maintenance"
    assert registered[0].order == 80
    assert registered[0].admin is True
    assert routes == [
        ("GET", "/api/updater"),
        ("POST", "/api/updater/check"),
        ("POST", "/api/updater/apply"),
        ("POST", "/api/updater/restart"),
    ]


def test_page_uses_the_shared_helpers_and_escapes_text():
    assert "api('/api/updater')" in page._SCRIPT
    assert "toast(" in page._SCRIPT
    assert "textContent" in page._SCRIPT
    assert "innerHTML" not in page._SCRIPT
    assert "127.0.0.1:8080" in page._BODY


def test_clip_cuts_a_long_git_error():
    clipped = page._clip("x" * 500)

    assert len(clipped) == 300
    assert clipped.endswith("...")

def test_a_git_error_hides_a_url_password():
    """git can echo the remote URL, and the URL may hold a token."""
    text = "fatal: unable to access 'https://user:tok@example.com/r.git/'"

    cleaned = updater._redact_url(text)

    assert cleaned == (
        "fatal: unable to access 'https://***@example.com/r.git/'"
    )
    assert "tok" not in cleaned
