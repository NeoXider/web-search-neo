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
