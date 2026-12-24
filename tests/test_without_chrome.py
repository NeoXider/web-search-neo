"""A machine without Chrome must still be a useful server.

HTTP fetches and the discovery topics never needed a browser. Search and the
browser actions need Chrome and should fail with a clear message that tells the
caller what still works instead of leaking Selenium's own doubled message.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from selenium.common.exceptions import WebDriverException

from web_search_neo import browser_tools
from web_search_neo import main


class _OfflineBridge:
    """A bridge nothing ever connects to, as on a machine with no Chrome."""

    def status(self, wait_seconds: float = 0.0) -> dict:
        return {
            "connected": False,
            "host": "127.0.0.1",
            "port": 8765,
            "startup_error": None,
            "browser": {},
        }


@pytest.fixture
def no_chrome(monkeypatch):
    """Make driver creation fail the way a machine without Chrome fails."""
    monkeypatch.setattr(
        browser_tools.webdriver,
        "Chrome",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            WebDriverException("Message: unknown error: cannot find Chrome binary")
        ),
    )
    monkeypatch.setattr(browser_tools, "_browser_available", None, raising=False)
    monkeypatch.setattr(browser_tools, "_browser_error", None, raising=False)
    # Faking a missing Chrome binary is not enough: the companion route needs no
    # binary of ours at all. On a developer machine that really has the
    # extension installed, the live bridge answers this test process and Chrome
    # looks available again, so the second route has to be absent too.
    monkeypatch.setattr(browser_tools, "get_chrome_bridge", _OfflineBridge)
    yield


def test_discovery_topics_do_not_need_a_browser(no_chrome):
    document = asyncio.run(main.web_info())
    assert document["public_tools"] == ["web_info", "web_action"]
    assert json.dumps(document)

    status = asyncio.run(main.web_info("search_status", {"check_live": False}))
    assert status["configured"] == ["chrome"]

    contract = asyncio.run(main.web_info("capabilities"))
    assert "time" not in contract["info_topics"]
    assert contract["now"]["year"] >= 2024
    assert contract["now"]["region"]


def test_fetch_actions_do_not_need_a_browser(no_chrome, local_site):
    result = asyncio.run(
        main.web_action(
            [
                {"action": "fetch_text", "url": f"{local_site.base_url}/page"},
                {"action": "fetch_links", "url": f"{local_site.base_url}/page"},
            ]
        )
    )
    assert result["success"] is True, result
    assert "Visible body text" in result["results"][0]["data"]
    assert result["results"][1]["data"]


def test_plugin_search_provider_runs_without_a_browser(no_chrome, monkeypatch):
    from web_search_neo import msp_search

    monkeypatch.setattr(msp_search, "ENGINE_ORDER", ["plugin_search"])
    monkeypatch.setitem(
        msp_search.SEARCH_PROVIDERS,
        "plugin_search",
        msp_search.FunctionSearchProvider(
            "plugin_search",
            lambda *_args: [{"title": "T", "url": "https://example.test", "snippet": "s"}],
            "https://example.test/?q={query}",
        ),
    )
    result = asyncio.run(main.web_action([{"action": "search", "query": "anything"}]))
    assert result["success"] is True, result
    assert result["results"][0]["data"]["results"]


def test_default_chrome_search_fails_helpfully_without_a_browser(no_chrome):
    from web_search_neo import msp_search

    response = msp_search.search_web("anything", fallback=False)
    assert response["success"] is False
    assert response["engine_used"] is None
    assert response["engines_without_results"] == []
    assert response["errors"]["chrome"]["kind"] == "provider_error"


def test_opening_a_page_explains_the_missing_browser(no_chrome):
    result = asyncio.run(
        main.web_action(
            [
                {
                    "action": "open",
                    "url": "https://example.test",
                    "session_id": "no-chrome",
                    "profile_mode": "temporary",
                }
            ]
        )
    )
    error = result["results"][0]["error"]
    assert result["results"][0]["success"] is False
    assert "Chrome is unavailable" in error
    assert "not found on this machine" in error
    # The caller must learn what still works, not just that something broke.
    assert "search_web" in error and "fetch_text" in error
    # Selenium's raw text doubles its own prefix; that must not reach the caller.
    assert "Message: Message:" not in error


def test_browser_status_reports_the_reason_and_what_still_works(no_chrome):
    asyncio.run(
        main.web_action(
            [
                {
                    "action": "open",
                    "url": "https://example.test",
                    "session_id": "no-chrome-status",
                    "profile_mode": "temporary",
                }
            ]
        )
    )
    status = asyncio.run(main.web_info("browser_status"))
    assert status["available"] is False
    assert "Chrome is unavailable" in status["availability_error"]
    assert "do not" in status["next"]
    assert status["current_chrome"]["expected_version"]
