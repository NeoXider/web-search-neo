"""A page script that outlives its timeout is stopped, not left running.

Giving up the wait used to leave the script spinning in the page: a synchronous
loop over a large DOM kept the tab's main thread busy, and every later command
on that tab queued behind it until the client gave up after minutes (GamePush
panel, 2026-12-09).
"""

from __future__ import annotations

import pytest

from web_search_neo.chrome_bridge import ChromeBridgeDriver


class _HangingBridge:
    def __init__(self, refuse_terminate: bool = False) -> None:
        self.sent: list[str] = []
        self.refuse_terminate = refuse_terminate

    def request(self, method, params=None, timeout=None):
        if method != "cdp.send":  # adopting the tab (tabs.get and the like) is not under test
            return {"id": 7, "url": "about:blank", "status": "complete"}
        self.sent.append(params["method"])
        if params["method"] == "Runtime.evaluate":
            raise TimeoutError("Bridge request timed out: cdp.send")
        if params["method"] == "Runtime.terminateExecution":
            if self.refuse_terminate:
                raise RuntimeError("Refused DevTools method 'Runtime.terminateExecution'")
            return {}
        raise AssertionError(params["method"])


@pytest.mark.parametrize("refuse", [False, True])
def test_a_timed_out_script_is_terminated_and_the_timeout_still_reported(refuse) -> None:
    bridge = _HangingBridge(refuse_terminate=refuse)
    driver = ChromeBridgeDriver(bridge=bridge, tab_id=7)

    with pytest.raises(TimeoutError):
        driver.execute_script("while (true) {}")

    assert bridge.sent == ["Runtime.evaluate", "Runtime.terminateExecution"]


def test_the_companion_forwards_terminate_execution() -> None:
    from web_search_neo import browser_tools

    assert "Runtime.terminateExecution" in browser_tools._expected_cdp_methods()["methods"]


def test_run_script_path_terminates_too() -> None:
    """run_script goes through execute_cdp_cmd, not _evaluate."""
    bridge = _HangingBridge()
    driver = ChromeBridgeDriver(bridge=bridge, tab_id=7)

    with pytest.raises(TimeoutError):
        driver.execute_cdp_cmd("Runtime.evaluate", {"expression": "while (true) {}"}, timeout=5)

    assert bridge.sent == ["Runtime.evaluate", "Runtime.terminateExecution"]


class _FrozenBridge(_HangingBridge):
    """Chrome 158: terminateExecution through chrome.debugger never answers on an endless loop."""

    def request(self, method, params=None, timeout=None):
        if method == "cdp.send" and params["method"] == "Runtime.terminateExecution":
            self.sent.append("Runtime.terminateExecution")
            raise TimeoutError("Bridge request timed out: cdp.send")
        return super().request(method, params, timeout)


@pytest.mark.parametrize("bridge_cls, frozen", [(_HangingBridge, False), (_FrozenBridge, True)])
def test_an_unstoppable_script_marks_the_tab_frozen(bridge_cls, frozen) -> None:
    driver = ChromeBridgeDriver(bridge=bridge_cls(), tab_id=7)

    with pytest.raises(TimeoutError):
        driver.execute_script("while (true) {}")

    assert getattr(driver, "_tab_frozen", False) is frozen


def test_a_refused_terminate_is_not_a_freeze() -> None:
    driver = ChromeBridgeDriver(bridge=_HangingBridge(refuse_terminate=True), tab_id=7)

    with pytest.raises(TimeoutError):
        driver.execute_script("while (true) {}")

    assert getattr(driver, "_tab_frozen", False) is False


def test_a_frozen_tab_is_replaced_by_a_fresh_one(monkeypatch) -> None:
    from types import SimpleNamespace

    from web_search_neo import browser_tools, frozen_tabs

    calls: list[tuple[str, dict]] = []

    class _Bridge:
        def request(self, method, params=None, timeout=None):
            calls.append((method, dict(params or {})))
            if method == "tabs.get":
                return {"id": params["tabId"], "url": "https://example.com/"}
            if method == "tabs.create":
                return {"id": 8}
            if method == "tabs.discard":
                return {"discarded": True, "removed": True, "id": 9}
            raise AssertionError(method)

    loaded: list[str] = []
    driver = SimpleNamespace(is_extension_bridge=True, _tab_frozen=True, bridge=_Bridge(),
                             tab_group="AI", get=loaded.append)
    session = SimpleNamespace(driver=driver, current_tab_id=7, pending_notice=None)

    def follow(session_id, sess, new_tab=None):
        sess.current_tab_id = new_tab
        sess.pending_notice = {"tab_followed": {"from": 7, "to": new_tab}}
        return new_tab

    monkeypatch.setattr(browser_tools, "_follow_replaced_tab", follow)

    moved = frozen_tabs.replace_frozen_tab("s", session)

    assert moved["replaced"] is True and moved["from"] == 7 and moved["to"] == 8
    assert moved["reloaded"] is True and loaded == ["https://example.com/"]
    assert session.current_tab_id == 8 and session.pending_notice is None
    assert driver._tab_frozen is False
    # the frozen tab is discarded while the session still holds it, before following
    assert [m for m, _ in calls] == ["tabs.get", "tabs.create", "tabs.discard"]
    assert calls[2][1] == {"tabId": 7}


def test_a_healthy_tab_is_left_alone() -> None:
    from types import SimpleNamespace

    from web_search_neo import frozen_tabs

    driver = SimpleNamespace(is_extension_bridge=True, _tab_frozen=False)
    assert frozen_tabs.replace_frozen_tab("s", SimpleNamespace(driver=driver, current_tab_id=7)) is None
