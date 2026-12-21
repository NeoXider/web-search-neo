"""Regression: a game in hidden Chrome used to clip the entire Windows cursor."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from types import SimpleNamespace

import pytest

from web_search_neo import browser_tools as browser
from web_search_neo import virtual_pointer


def test_current_chrome_and_other_platforms_keep_native_input(monkeypatch):
    monkeypatch.setattr(virtual_pointer, "sys", SimpleNamespace(platform="win32"))
    assert not virtual_pointer.enabled(SimpleNamespace(profile_mode="current"))
    for mode in ("temporary", "isolated", "persistent", "attach"):
        assert virtual_pointer.enabled(SimpleNamespace(profile_mode=mode))
    monkeypatch.setattr(virtual_pointer, "sys", SimpleNamespace(platform="linux"))
    assert not virtual_pointer.enabled(SimpleNamespace(profile_mode="temporary"))


def _cursor_bounds():
    if sys.platform == "win32":
        bounds = wintypes.RECT()
        assert ctypes.windll.user32.GetClipCursor(ctypes.byref(bounds))
        return bounds.left, bounds.top, bounds.right, bounds.bottom


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop confinement")
@pytest.mark.parametrize("host", [None, "127.0.0.1", "localhost"])
def test_game_click_locks_only_the_document(local_site, host):
    # Refuse to click without the guard, even on a developer's desktop.
    frame = "#game-frame" if host else None
    name = "virtual-lock-game"
    root = local_site.base_url + "/fixtures/games/"
    try:
        browser.open_page(root + ("iframe_host.html" if frame else "pointer.html"),
                          name, headless=True, profile_mode="temporary")
        driver = browser._get_session(name).driver
        if frame:
            driver.execute_async_script("""
                const f = document.querySelector('#game-frame');
                f.onload = () => arguments[1](true);
                f.src = arguments[0];
            """, root.replace("127.0.0.1", host) + "pointer.html")

        def game(script):
            if frame:
                driver.switch_to.frame(driver.find_element("css selector", frame))
            try:
                return driver.execute_script(script)
            finally:
                driver.switch_to.default_content()

        assert game("return !!document[Symbol.for('web-search-neo.pointer-lock')]")
        before = _cursor_bounds()
        browser.click("#lock", name, frame_selector=frame, trusted=True, wait_seconds=0)
        assert game("return window.__input.locked")
        assert _cursor_bounds() == before
        browser.pointer_action("move", 35000, -8000, name, coordinate_mode="relative",
                               frame_selector=frame, wait_seconds=0)
        assert game("return window.__input.lockDelta") == {"x": 35000, "y": -8000}
        assert _cursor_bounds() == before
        browser.press_keys(["Escape"], name, frame_selector=frame)
        assert not game("return window.__input.locked")
        assert _cursor_bounds() == before
    finally:
        browser.close_session(name)


def test_legacy_parked_window_is_protected_without_reloading(monkeypatch):
    monkeypatch.setattr(virtual_pointer, "sys", SimpleNamespace(platform="win32"))
    calls = []
    driver = SimpleNamespace(caps={"browserName": "chrome"}, execute_script=lambda _: bool(calls),
                             execute_cdp_cmd=lambda method, params: calls.append((method, params)))
    session = SimpleNamespace(driver=driver, profile_mode="isolated")
    virtual_pointer.protect_legacy_tab(session)
    virtual_pointer.protect_legacy_tab(session)
    assert calls == [("Page.addScriptToEvaluateOnNewDocument",
                      {"source": virtual_pointer.BOOTSTRAP, "runImmediately": True})]


@pytest.mark.parametrize("attached", [False, True])
def test_failed_protection_does_not_leave_an_unprotected_driver(monkeypatch, attached):
    monkeypatch.setattr(virtual_pointer, "sys", SimpleNamespace(platform="win32"))
    cleanup = []
    driver = SimpleNamespace(caps={}, quit=lambda: cleanup.append("quit"),
                             service=SimpleNamespace(stop=lambda: cleanup.append("detach")))
    with pytest.raises(RuntimeError, match="BiDi"):
        virtual_pointer.install(driver, attached=attached)
    assert cleanup == ["detach" if attached else "quit"]
