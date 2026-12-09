"""Pages frozen by a runaway script: stopping the script, and what a session does next.

A synchronous endless loop (or reading ``innerText`` of every element on a large
page) keeps the page's main thread busy after the caller stopped waiting, and every
later command on that tab - a script, a click, a screenshot, even closing it -
queues behind it. Measured 09.12.2026 on Chrome 158:

* in the user's own Chrome (companion), ``Runtime.terminateExecution`` sent through
  ``chrome.debugger`` stops a slow await but never answers for a real loop, a fresh
  debugger attach waits on the busy thread, and ``chrome.tabs.remove`` hangs. The
  session therefore moves to a fresh tab with the same URL, and the frozen tab is
  discarded (companion ``tabs.discard`` drops the renderer without asking it);
* in a separate Selenium browser, chromedriver itself waits on the frozen page, so
  any further request waits out the 120 s HTTP timeout plus two urllib3 retries
  (98 s up to 4.5 min for one step). Such a session can only be closed; every other
  step is refused at once (``frozen_session_error``).
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("web_search_neo.frozen_tabs")


def terminate_page_script(bridge: Any, tab_id: Any, frame_session_id: Any) -> bool | None:
    """Ask the companion to stop the page's script: False stopped, True frozen, None refused.

    An older companion that does not forward the method refuses it at once; that
    is not a freeze.
    """
    try:
        bridge.request(
            "cdp.send",
            {"tabId": tab_id, "sessionId": frame_session_id,
             "method": "Runtime.terminateExecution", "params": {}},
            timeout=5.0,
        )
        return False
    except TimeoutError:
        return True
    except Exception:  # noqa: BLE001 - best effort; the script timeout is reported either way
        return None


def frozen_session_error(session_id: str | None) -> str | None:
    """Why a step must not touch this Selenium session's page (``_wsn_hung``), or None."""
    if not session_id:
        return None
    from web_search_neo import browser_tools

    with browser_tools._sessions_lock:
        session = browser_tools._sessions.get(str(session_id))
    driver = getattr(session, "driver", None)
    if driver is None or not getattr(driver, "_wsn_hung", False):
        return None
    return (
        f"Session '{session_id}' is frozen: a script ran into an endless loop and its page "
        "stopped answering, so every command on it would wait minutes. Close it "
        f'(web_action [{{"action":"close","session_id":"{session_id}"}}] stops its browser) '
        "and open the page again."
    )


def replace_frozen_tab(session_id: str, session: Any) -> dict[str, Any] | None:
    """Move a companion session off a tab its script froze; None when there is nothing to do.

    Opens a fresh background tab, discards the frozen one while the session still
    holds its claim, follows the fresh tab and loads the same URL there. Page state
    is lost; the answer says so.
    """
    driver = session.driver
    if not getattr(driver, "is_extension_bridge", False) or not getattr(driver, "_tab_frozen", False):
        return None
    from web_search_neo import browser_tools

    brief = browser_tools._brief_error
    bridge = driver.bridge
    old_tab = session.current_tab_id
    try:
        url = str((bridge.request("tabs.get", {"tabId": old_tab}, timeout=5.0) or {}).get("url") or "")
    except Exception:
        url = ""
    try:
        created = bridge.request(
            "tabs.create",
            {"url": "about:blank", "group": getattr(driver, "tab_group", None) or "AI", "active": False},
            timeout=30.0,
        )
        new_tab = int(created["id"])
    except Exception as exc:
        return {"from": old_tab, "replaced": False, "error": f"no fresh tab: {brief(exc)}"}
    try:  # while the frozen tab is still this session's claim
        old_closed: Any = bridge.request("tabs.discard", {"tabId": old_tab}, timeout=10.0)
    except Exception as exc:  # an older companion has no tabs.discard
        old_closed = {"discarded": False, "error": brief(exc)}
    try:
        browser_tools._follow_replaced_tab(session_id, session, new_tab=new_tab)
    except Exception as exc:
        return {"from": old_tab, "replaced": False, "error": f"could not follow tab {new_tab}: {brief(exc)}"}
    driver._tab_frozen = False
    reloaded = False
    if url.startswith(("http://", "https://")):
        try:
            driver.get(url)
            reloaded = True
        except Exception as exc:
            logger.warning("Reloading %s in fresh tab %s failed: %s", url, new_tab, brief(exc))
    session.pending_notice = None
    logger.info("Session '%s' left frozen tab %s for %s", session_id, old_tab, new_tab)
    return {"from": old_tab, "to": new_tab, "replaced": True, "url": url, "reloaded": reloaded,
            "frozen_tab": old_closed}


def after_timeout(session_id: str, session: Any, answer: dict[str, Any]) -> dict[str, Any]:
    """A run_script answer that timed out: move off a frozen companion tab and say so."""
    if not answer.get("timed_out"):
        return answer
    moved = replace_frozen_tab(session_id, session)
    if moved is None:
        return answer
    answer["tab_replaced"] = moved
    if moved.get("replaced"):
        answer["error"] = (
            f"The script ran past its time limit in an endless loop and froze tab {moved['from']}; "
            f"Chrome cannot stop such a script, so the session moved to fresh tab {moved['to']}"
            + (f" and loaded {moved['url']} again" if moved.get("reloaded") else "")
            + ". Page state from before (inputs, scroll, script variables) is gone; the session "
            "is usable right away. Bound loops over large pages (querySelectorAll on every "
            "element) to avoid this."
        )
    return answer
