"""Chrome/Google search provider: registry, result extraction and cleanup."""

from __future__ import annotations

import pytest

from web_search_neo import browser_tools, msp_search


def test_chrome_is_the_only_built_in_engine():
    assert msp_search.default_engine() == "chrome"
    assert msp_search.ENGINE_ORDER[0] == "chrome"
    assert isinstance(msp_search.SEARCH_PROVIDERS["chrome"], msp_search.ChromeSearchProvider)


def test_chrome_provider_extracts_normalized_rows_and_closes_the_tab(monkeypatch):
    calls = {"open": [], "js": [], "close": []}

    def fake_open_page(url, **kwargs):
        calls["open"].append((url, kwargs))
        return {"session_id": kwargs["session_id"], "challenge_detected": None}

    def fake_execute_js(script, **kwargs):
        calls["js"].append((script, kwargs))
        return {
            "success": True,
            "value": {
                "challenge": False,
                "reason": "",
                "results": [
                    {"title": "  One   title ", "url": " https://one.example/page ", "snippet": " snip   one "},
                    {"title": "Not a link", "url": "javascript:alert(1)", "snippet": "x"},
                    {"title": "Two", "url": "https://two.example/", "snippet": ""},
                    {"title": "Three", "url": "https://three.example/", "snippet": "extra"},
                ],
            },
        }

    def fake_close_session(session_id):
        calls["close"].append(session_id)
        return {"closed": True}

    monkeypatch.setattr(browser_tools, "open_page", fake_open_page)
    monkeypatch.setattr(browser_tools, "execute_js", fake_execute_js)
    monkeypatch.setattr(browser_tools, "close_session", fake_close_session)

    provider = msp_search.ChromeSearchProvider()
    rows = provider.search("python asyncio", 2, 15.0)

    assert rows == [
        {"title": "One title", "url": "https://one.example/page", "snippet": "snip one"},
        {"title": "Two", "url": "https://two.example/", "snippet": ""},
    ]
    url, opened = calls["open"][0]
    assert url == "https://www.google.com/search?q=python+asyncio&num=2"
    assert opened["profile_mode"] == "auto"
    assert opened["label_tab"] is False
    assert opened["width"] == 1366 and opened["height"] == 900
    assert opened["timeout_seconds"] == 15.0
    session_id = opened["session_id"]
    assert session_id.startswith("wsn-search-")
    script, js = calls["js"][0]
    assert "a h3" in script
    assert js["args"] == [2]
    assert js["session_id"] == session_id
    assert 0 < js["timeout_seconds"] <= 15.0
    assert calls["close"] == [session_id]


def test_challenge_on_open_page_is_reported_and_tab_is_closed(monkeypatch):
    closed = []
    monkeypatch.setattr(
        browser_tools,
        "open_page",
        lambda url, **kwargs: {"session_id": kwargs["session_id"], "challenge_detected": "captcha"},
    )
    monkeypatch.setattr(browser_tools, "execute_js", lambda *a, **k: pytest.fail("script must not run"))
    monkeypatch.setattr(browser_tools, "close_session", lambda sid: closed.append(sid) or {"closed": True})

    with pytest.raises(msp_search.SearchProviderError) as excinfo:
        msp_search.ChromeSearchProvider().search("query", 5, 10.0)
    assert excinfo.value.kind == "challenge"
    assert len(closed) == 1


def test_challenge_from_extraction_script_is_reported(monkeypatch):
    closed = []
    monkeypatch.setattr(
        browser_tools,
        "open_page",
        lambda url, **kwargs: {"session_id": kwargs["session_id"], "challenge_detected": None},
    )
    monkeypatch.setattr(
        browser_tools,
        "execute_js",
        lambda *a, **k: {
            "success": True,
            "value": {"challenge": True, "reason": "unusual traffic", "results": []},
        },
    )
    monkeypatch.setattr(browser_tools, "close_session", lambda sid: closed.append(sid) or {"closed": True})

    with pytest.raises(msp_search.SearchProviderError) as excinfo:
        msp_search.ChromeSearchProvider().search("query", 5, 10.0)
    assert excinfo.value.kind == "challenge"
    assert "unusual traffic" in str(excinfo.value)
    assert len(closed) == 1


def test_script_timeout_without_challenge_is_a_provider_error(monkeypatch):
    monkeypatch.setattr(
        browser_tools,
        "open_page",
        lambda url, **kwargs: {"session_id": kwargs["session_id"], "challenge_detected": None},
    )
    monkeypatch.setattr(
        browser_tools,
        "execute_js",
        lambda *a, **k: {"success": False, "error": "Timed out waiting for script", "challenge_detected": None},
    )
    monkeypatch.setattr(browser_tools, "close_session", lambda sid: {"closed": True})

    with pytest.raises(msp_search.SearchProviderError) as excinfo:
        msp_search.ChromeSearchProvider().search("query", 5, 10.0)
    assert excinfo.value.kind == "timeout"
    assert "Timed out" in str(excinfo.value)


def test_script_challenge_flag_marks_failure_as_challenge(monkeypatch):
    monkeypatch.setattr(
        browser_tools,
        "open_page",
        lambda url, **kwargs: {"session_id": kwargs["session_id"], "challenge_detected": None},
    )
    monkeypatch.setattr(
        browser_tools,
        "execute_js",
        lambda *a, **k: {"success": False, "error": "page blocked", "challenge_detected": True},
    )
    monkeypatch.setattr(browser_tools, "close_session", lambda sid: {"closed": True})

    with pytest.raises(msp_search.SearchProviderError) as excinfo:
        msp_search.ChromeSearchProvider().search("query", 5, 10.0)
    assert excinfo.value.kind == "challenge"


def test_missing_browser_becomes_provider_error_and_session_is_cleaned(monkeypatch):
    closed = []

    def fail_open(url, **kwargs):
        raise RuntimeError("Chrome is unavailable: could not find Google Chrome")

    monkeypatch.setattr(browser_tools, "open_page", fail_open)
    monkeypatch.setattr(browser_tools, "close_session", lambda sid: closed.append(sid) or {"closed": True})

    with pytest.raises(msp_search.SearchProviderError) as excinfo:
        msp_search.ChromeSearchProvider().search("query", 5, 10.0)
    assert excinfo.value.kind == "provider_error"
    assert "Chrome is unavailable" in str(excinfo.value)
    assert len(closed) == 1


def test_empty_results_are_not_an_error(monkeypatch):
    monkeypatch.setattr(
        browser_tools,
        "open_page",
        lambda url, **kwargs: {"session_id": kwargs["session_id"], "challenge_detected": None},
    )
    monkeypatch.setattr(
        browser_tools,
        "execute_js",
        lambda *a, **k: {"success": True, "value": {"challenge": False, "results": []}},
    )
    monkeypatch.setattr(browser_tools, "close_session", lambda sid: {"closed": True})

    assert msp_search.ChromeSearchProvider().search("nothing matches this", 5, 10.0) == []


def test_attempt_timeout_honours_provider_ceiling():
    assert msp_search._attempt_timeout("chrome", 60.0) == 30.0
    assert msp_search._attempt_timeout("chrome", 7.0) == 7.0
    assert msp_search._attempt_timeout("missing_provider", 60.0) == msp_search.MAX_PROVIDER_ATTEMPT_SECONDS


def test_search_web_defaults_to_chrome(monkeypatch):
    captured = {}

    def fake_search(query, num, timeout_seconds):
        captured["query"] = query
        return [{"title": "Result", "url": "https://example.com/", "snippet": "ok"}]

    provider = msp_search.FunctionSearchProvider("chrome", fake_search)
    monkeypatch.setitem(msp_search.SEARCH_PROVIDERS, "chrome", provider)
    msp_search._search_cache.clear()
    try:
        response = msp_search.search_web("python asyncio", num=1, fresh=True)
    finally:
        msp_search._search_cache.clear()

    assert response["success"] is True
    assert response["requested_engine"] == "chrome"
    assert response["engine_used"] == "chrome"
    assert response["fallback_used"] is False
    assert captured["query"] == "python asyncio"
