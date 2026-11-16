"""Explicit navigation uses the claimed current tab; failures never discard its claim."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from web_search_neo import browser_tools, extra_actions
from web_search_neo.chrome_bridge import ChromeBridgeDriver


@pytest.fixture
def claimed(monkeypatch):
    bridge = SimpleNamespace(calls=[], url="https://example.test/before", fail=False)

    def request(method, params, **options):
        bridge.calls.append((method, params))
        if method != "tabs.navigate":
            raise AssertionError(f"Unexpected bridge command {method}")
        if bridge.fail:
            raise TimeoutError("navigation acknowledgement was not delivered")
        bridge.url = params["url"]
        return {"id": params["tabId"], "url": bridge.url}

    bridge.request = request
    driver = ChromeBridgeDriver.__new__(ChromeBridgeDriver)
    driver.bridge, driver.tab_id, driver.foreground = bridge, 71, False
    driver._frame_session_id = driver._same_origin_frame_selector = None
    driver._page_load_timeout = 20
    session = browser_tools.BrowserSession(driver=driver, headless=False, profile_mode="current",
        current_tab_id=71, owns_tab=False, owns_browser=True)
    monkeypatch.setattr(browser_tools, "_sessions", {"visible": session})
    monkeypatch.setattr(extra_actions, "_owned_session", lambda name: session)
    monkeypatch.setattr(browser_tools, "_reset_session_runtime_state", lambda session: None)
    monkeypatch.setattr(browser_tools, "_wait_until_ready", lambda driver, timeout: None)
    monkeypatch.setattr(browser_tools, "_page_summary", lambda driver, name: {"url": bridge.url, "session_id": name})
    monkeypatch.setattr(browser_tools, "_remember_parked", lambda *args: None)

    def forbidden_open(*args, **options):
        bridge.calls.append(("tabs.create", {}))
        raise AssertionError("navigate must not enter open's borrowed-tab replacement path")

    monkeypatch.setattr(browser_tools, "open_page", forbidden_open)
    yield session, bridge
    browser_tools._sessions.clear()


def test_navigate_updates_the_same_borrowed_tab_without_taking_ownership(claimed):
    session, bridge = claimed
    response = asyncio.run(extra_actions.browser_navigate("https://example.test/after", "visible"))
    assert bridge.calls == [("tabs.navigate", {"tabId": 71, "url": "https://example.test/after", "active": False})]
    assert response["url"] == "https://example.test/after" and response["current_tab_id"] == 71
    assert browser_tools._sessions["visible"] is session and session.owns_tab is False


def test_failed_navigation_keeps_the_borrowed_session_available_for_read_only_recovery(claimed):
    session, bridge = claimed
    bridge.fail = True
    with pytest.raises(TimeoutError, match="acknowledgement"):
        asyncio.run(extra_actions.browser_navigate("https://example.test/after", "visible"))
    assert [method for method, params in bridge.calls] == ["tabs.navigate"]
    assert browser_tools._sessions["visible"] is session and session.current_tab_id == 71
    assert session.owns_tab is False


def test_native_owned_navigation_keeps_the_existing_open_route(claimed, monkeypatch):
    session, bridge = claimed
    session.profile_mode, session.headless = "isolated", True
    session.driver = SimpleNamespace(execute_script=lambda script: [1200, 800])
    seen = []
    monkeypatch.setattr(browser_tools, "open_page", lambda url, **options: seen.append((url, options)) or {"url": url})
    asyncio.run(extra_actions.browser_navigate("https://example.test/after", "visible"))
    assert seen[0][1]["width"] == 1200 and seen[0][1]["height"] == 800
    assert seen[0][1]["profile_mode"] == "isolated" and bridge.calls == []
