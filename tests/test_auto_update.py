"""Auto-update watchers: safe upstream check, throttled launch and restart signals."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest

from web_search_neo import auto_update, companion_update


class FakeRunner:
    def __init__(self, answers):
        self.answers = {tuple(key): value for key, value in answers.items()}
        self.calls = []

    def __call__(self, command, cwd):
        key = tuple(command)
        self.calls.append((command, cwd))
        if key not in self.answers:
            raise AssertionError(f"unexpected git command: {command}")
        return self.answers[key]


def runner_for(behind="0", status="", upstream="origin/main", head="abc123"):
    return FakeRunner(
        {
            ("git", "status", "--porcelain"): (0, status),
            ("git", "rev-parse", "HEAD"): (0, f"{head}\n"),
            ("git", "rev-parse", "--abbrev-ref", "@{u}"): (0, f"{upstream}\n"),
            ("git", "fetch", "--prune"): (0, ""),
            ("git", "rev-list", "--count", "HEAD..@{u}"): (0, f"{behind}\n"),
        }
    )


def test_check_behind_reports_already_current():
    runner = runner_for(behind="0")
    result = auto_update.check_behind(Path("C:/repo"), runner)
    assert result == {
        "available": False,
        "reason": "already_current",
        "behind": 0,
        "head": "abc123",
        "branch": "origin/main",
    }
    assert ("git", "fetch", "--prune") in [tuple(call[0]) for call in runner.calls]


def test_check_behind_reports_available_commits():
    runner = runner_for(behind="3", head="def456")
    result = auto_update.check_behind(Path("C:/repo"), runner)
    assert result == {
        "available": True,
        "behind": 3,
        "head": "def456",
        "branch": "origin/main",
    }


def test_check_behind_refuses_dirty_tree_and_ignores_untracked():
    runner = runner_for(status=" M web_search_neo/x.py\n?? scratch.txt\n M README.md\n")
    result = auto_update.check_behind(Path("C:/repo"), runner)
    assert result["available"] is False
    assert result["reason"] == "uncommitted_work"
    assert result["count"] == 2
    assert result["paths"] == ["web_search_neo/x.py", "README.md"]
    assert len(runner.calls) == 1


def test_check_behind_reports_no_upstream_and_fetch_failure():
    no_upstream = FakeRunner(
        {
            ("git", "status", "--porcelain"): (0, ""),
            ("git", "rev-parse", "HEAD"): (0, "abc123\n"),
            ("git", "rev-parse", "--abbrev-ref", "@{u}"): (128, "fatal: no upstream"),
        }
    )
    result = auto_update.check_behind(Path("C:/repo"), no_upstream)
    assert result["available"] is False
    assert result["reason"] == "no_upstream"
    assert result["head"] == "abc123"

    fetch_fails = FakeRunner(
        {
            ("git", "status", "--porcelain"): (0, ""),
            ("git", "rev-parse", "HEAD"): (0, "abc123\n"),
            ("git", "rev-parse", "--abbrev-ref", "@{u}"): (0, "origin/main\n"),
            ("git", "fetch", "--prune"): (1, "network down"),
        }
    )
    result = auto_update.check_behind(Path("C:/repo"), fetch_fails)
    assert result["available"] is False
    assert result["reason"] == "fetch_failed"
    assert result["branch"] == "origin/main"
    assert "network down" in result["detail"]


def test_auto_update_env_toggle_and_paths(monkeypatch, tmp_path):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv(auto_update.ENABLED_ENV, raising=False)
    assert auto_update.auto_update_enabled() is True
    monkeypatch.setenv(auto_update.ENABLED_ENV, "0")
    assert auto_update.auto_update_enabled() is False
    monkeypatch.setenv(auto_update.ENABLED_ENV, "yes")
    assert auto_update.auto_update_enabled() is True

    monkeypatch.setenv("PYTEST_CURRENT_TEST", "some test")
    assert auto_update.auto_update_enabled() is False

    state = tmp_path / "state.json"
    log = tmp_path / "auto.log"
    monkeypatch.setenv(auto_update.STATE_ENV, str(state))
    monkeypatch.setenv(auto_update.LOG_ENV, str(log))
    assert auto_update.state_path() == state
    assert auto_update.log_path() == log


def test_worker_watcher_enabled_requires_worker_env(monkeypatch):
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv(auto_update.ENABLED_ENV, raising=False)
    monkeypatch.delenv(auto_update.WORKER_ENV, raising=False)
    assert auto_update.worker_watcher_enabled() is False
    monkeypatch.setenv(auto_update.WORKER_ENV, "1")
    assert auto_update.worker_watcher_enabled() is True
    monkeypatch.setenv(auto_update.ENABLED_ENV, "off")
    assert auto_update.worker_watcher_enabled() is False


def test_worker_tick_restarts_only_when_idle_without_sessions(monkeypatch):
    monkeypatch.setattr(auto_update, "head_commit", lambda root, runner: "newhead")
    root = Path("C:/repo")
    assert auto_update.worker_tick(known_head="oldhead", runner=object(), root=root)["action"] == "restart"
    wait = auto_update.worker_tick(known_head="oldhead", runner=object(), root=root, sessions=2)
    assert wait["action"] == "wait"
    assert auto_update.worker_tick(known_head="oldhead", runner=object(), root=root, idle=False)["action"] == "wait"
    assert auto_update.worker_tick(known_head="oldhead", runner=object(), root=root, idle=False)["head"] == "newhead"
    adopted = auto_update.worker_tick(known_head=None, runner=object(), root=root)
    assert adopted == {"action": "none", "head": "newhead"}
    none = auto_update.worker_tick(known_head="newhead", runner=object(), root=root)
    assert none["action"] == "none"


def test_auto_update_waits_for_an_isolated_browser_or_waiting_macro(monkeypatch):
    from web_search_neo import browser_tools, macro_jobs, mcp_compat

    monkeypatch.setattr(mcp_compat, "active_tool_calls", lambda: 0)
    monkeypatch.setattr(browser_tools, "_pending_sessions", set())
    monkeypatch.setattr(browser_tools, "_sessions", {"game": object()})
    monkeypatch.setattr(macro_jobs, "_JOBS", {})
    assert not auto_update._worker_idle()
    browser_tools._sessions.clear()
    macro_jobs._JOBS["demo"] = {"state": "waiting", "session": "game"}
    assert not auto_update._worker_idle()
    macro_jobs._JOBS.clear()
    assert auto_update._worker_idle()


def test_worker_tick_without_checkout_is_a_noop(monkeypatch):
    monkeypatch.setattr(auto_update, "checkout_root", lambda package_file=None: None)
    result = auto_update.worker_tick(known_head="x", runner=object())
    assert result["action"] == "none"
    assert result["reason"] == "not_a_checkout"


def test_maybe_launch_update_throttles_and_logs_source(monkeypatch, tmp_path):
    state = tmp_path / "state.json"
    log = tmp_path / "update.log"
    monkeypatch.setenv(auto_update.STATE_ENV, str(state))
    monkeypatch.setattr(auto_update, "checkout_root", lambda package_file=None: tmp_path)
    monkeypatch.setattr(companion_update, "package_checkout", lambda path: str(tmp_path))
    monkeypatch.setattr(companion_update, "update_log_path", lambda: log)
    monkeypatch.setattr(
        auto_update,
        "check_behind",
        lambda root, runner: {"available": True, "behind": 2, "head": "abc", "branch": "origin/main"},
    )
    spawns = []

    def spawn(command, **kwargs):
        spawns.append((command, kwargs))
        return object()

    first = auto_update.maybe_launch_update(
        package_file=str(tmp_path / "pkg"),
        spawn=spawn,
        now=1000.0,
    )
    assert first["launched"] is True
    assert first["check"]["behind"] == 2
    assert len(spawns) == 1
    assert spawns[0][0][-2:] == ["web_search_neo.main", "--update"]
    assert "update from the auto-update" in log.read_text(encoding="utf-8")

    second = auto_update.maybe_launch_update(
        package_file=str(tmp_path / "pkg"),
        spawn=spawn,
        now=1010.0,
    )
    assert second == {
        "launched": False,
        "reason": "throttled",
        "last_launch_at": 1000.0,
    }
    assert len(spawns) == 1
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert saved["last_launch_at"] == 1000.0

    later = auto_update.maybe_launch_update(
        package_file=str(tmp_path / "pkg"),
        spawn=spawn,
        now=1000.0 + auto_update.MIN_LAUNCH_GAP_SECONDS + 5,
    )
    assert later["launched"] is True
    assert len(spawns) == 2


def test_maybe_launch_update_does_not_spawn_when_current(monkeypatch, tmp_path):
    monkeypatch.setenv(auto_update.STATE_ENV, str(tmp_path / "state.json"))
    monkeypatch.setattr(auto_update, "checkout_root", lambda package_file=None: tmp_path)
    monkeypatch.setattr(
        auto_update,
        "check_behind",
        lambda root, runner: {
            "available": False,
            "reason": "already_current",
            "behind": 0,
            "head": "abc",
            "branch": "origin/main",
        },
    )
    spawns = []
    result = auto_update.maybe_launch_update(spawn=lambda *a, **k: spawns.append(1), now=50.0)
    assert result["launched"] is False
    assert result["reason"] == "already_current"
    assert spawns == []


class DummyDaemon:
    def __init__(self, claims=None, stopped=False):
        self._lock = threading.Lock()
        self._claims = dict(claims or {})
        self._stopped = threading.Event()
        if stopped:
            self._stopped.set()


def test_daemon_tick_skips_when_stopped_or_claimed(monkeypatch):
    monkeypatch.setattr(auto_update, "maybe_launch_update", lambda **kwargs: pytest.fail("must not launch"))
    stopped = auto_update.daemon_tick(DummyDaemon(stopped=True))
    assert stopped == {"launched": False, "reason": "stopped"}
    claimed = auto_update.daemon_tick(DummyDaemon(claims={1: object(), 2: object()}))
    assert claimed == {"launched": False, "reason": "agent_driving_tab", "claimed_tabs": 2}


def test_daemon_tick_launches_when_idle(monkeypatch):
    seen = {}

    def fake_launch(**kwargs):
        seen.update(kwargs)
        return {"launched": True}

    monkeypatch.setattr(auto_update, "maybe_launch_update", fake_launch)
    result = auto_update.daemon_tick(DummyDaemon())
    assert result == {"launched": True}
    assert seen["source"] == "auto-update"
    assert seen["now"] is None
