"""A Selenium session frozen by an endless script fails fast instead of waiting minutes.

After a 5 s script timeout, chromedriver stays stuck on the frozen page; the
window check after the step (GET /window/handles) waited out the 120 s HTTP
timeout twice more through urllib3 retries: 98 s up to 4.5 min for one step
(measured 09.12.2026).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from web_search_neo import browser_tools, dispatch, frozen_tabs, main, tab_actions


class _FrozenDriver:
    _wsn_hung = True

    @property
    def window_handles(self):  # chromedriver would wait on the frozen page here
        raise AssertionError("a frozen session must not be asked for its windows")


@pytest.fixture
def frozen(monkeypatch):
    session = SimpleNamespace(driver=_FrozenDriver(), lock=None)
    monkeypatch.setitem(browser_tools._sessions, "fz", session)
    return session


def test_a_frozen_session_is_reported(frozen) -> None:
    message = frozen_tabs.frozen_session_error("fz")
    assert message and "frozen" in message and '"action":"close"' in message
    assert frozen_tabs.frozen_session_error("not-there") is None
    assert frozen_tabs.frozen_session_error(None) is None


def test_a_healthy_session_is_not(monkeypatch) -> None:
    monkeypatch.setitem(browser_tools._sessions, "ok", SimpleNamespace(driver=SimpleNamespace(_wsn_hung=False)))
    assert frozen_tabs.frozen_session_error("ok") is None


def test_window_observation_skips_a_frozen_session(frozen) -> None:
    assert tab_actions._session("fz") is None
    assert tab_actions._report("fz", "w1", {"success": False}, False) == {"success": False}
    assert tab_actions._closed_during("fz", "w1", RuntimeError("x")) is None


def test_steps_on_a_frozen_session_fail_at_once_but_close_runs(frozen, monkeypatch) -> None:
    ran: list[str] = []

    async def fake_run_following_tab(facade, spec, action_name, validated):
        ran.append(action_name)
        return {"success": True}

    monkeypatch.setattr(dispatch, "run_following_tab", fake_run_following_tab)
    result = asyncio.run(main._execute_actions([
        {"action": "run_script", "script": "return 1", "session_id": "fz"},
        {"action": "close", "session_id": "fz"},
    ], continue_on_error=True))
    first, second = result["results"]
    assert first["success"] is False and first.get("frozen_session") is True
    assert "frozen" in first["error"]
    assert ran == ["close"]
    assert second["success"] is True
