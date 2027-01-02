"""Wait for the requested DOM state within the caller's page-load budget.

`open` polls ``document.readyState`` until it reads "complete". Each poll is a
script the page's own thread has to answer, and a heavy page on a busy machine
can leave one unanswered for longer than the whole wait was meant to last. Two
things went wrong with that (2026-11-11, sixteen cores at 100 %): the first
unanswered poll ended `open` with a bridge timeout although most of its
``timeout_seconds`` were left, and once that was tolerated a wait of 120 s ran
on for minutes because every poll waited out the full command limit.

So a poll here is short and never longer than the time that is left, an
unanswered one means "not ready yet", and the error at the end says which of the
two it was: a page that kept answering "interactive" is still fetching
something, a page that never answered is starved of CPU.
"""

from __future__ import annotations

import time
from typing import Any, Callable

from selenium.common.exceptions import TimeoutException

PROBE_SECONDS = 5.0
_READY_EXPRESSION = "document.readyState"


def _ready_state(driver: Any, limit: float) -> str | None:
    """``document.readyState``, or None when the page did not answer within ``limit``."""
    try:
        if getattr(driver, "is_extension_bridge", False):
            params = {"expression": _READY_EXPRESSION, "returnByValue": True}
            probe = getattr(driver, "probe_ready_state", None)
            answer = (probe(params, limit) if callable(probe)
                      else driver.execute_cdp_cmd("Runtime.evaluate", params, timeout=limit))
            return str(((answer or {}).get("result") or {}).get("value") or "") or None
        return str(driver.execute_script(f"return {_READY_EXPRESSION}") or "") or None
    except TimeoutError:
        return None


def wait_until_ready(
    driver: Any,
    timeout_seconds: float,
    *,
    now: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    deadline: float | None = None,
    wait_until: str = "complete",
) -> None:
    """Poll for the requested DOM state within the remaining load budget."""
    timeout = max(1.0, float(timeout_seconds))
    deadline = now() + timeout if deadline is None else deadline
    state: str | None = None
    while (remaining := deadline - now()) > 0:
        state = _ready_state(driver, min(PROBE_SECONDS, remaining))
        if state == "complete" or (state == "interactive" and wait_until == "interactive"):
            return
        sleep(max(0.0, min(0.5 if state else 0.1, deadline - now())))
    seen = f"document.readyState was still '{state}'" if state else "the page left the question unanswered"
    raise TimeoutException(
        f"the page did not finish loading within {timeout:.0f} s ({seen}); "
        "a heavy page or a busy machine needs a larger timeout_seconds"
    )


def navigate_and_wait(
    driver: Any, url: str, timeout_seconds: float, wait_until: str = "complete",
) -> None:
    """Use a single current-Chrome load budget for navigation and its DOM wait."""
    if wait_until not in {"complete", "interactive"}:
        raise ValueError("wait_until must be 'complete' or 'interactive'")
    timeout = max(1.0, float(timeout_seconds))
    navigate = getattr(driver, "navigate_with_load_budget", None)
    if callable(navigate) and getattr(driver, "is_extension_bridge", False):
        deadline = time.monotonic() + timeout
        tab = navigate(url, timeout, wait_until)
        if tab.get("navigation_committed") is False:
            raise TimeoutException(f"Chrome did not commit the requested navigation within {timeout:.0f} s.")
        wait_until_ready(driver, timeout, deadline=deadline, wait_until=wait_until)
    else:
        driver.get(url)
        wait_until_ready(driver, timeout, wait_until=wait_until)
