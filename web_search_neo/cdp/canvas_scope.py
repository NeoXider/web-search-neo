"""Tab-scoped canvas look and pointer-lock operations over browser primitives."""

from __future__ import annotations

import time
from typing import Any, Callable

from web_search_neo.sessions.models import BrowserSession


def read_pointer_lock(session: BrowserSession, frame_selector: str | None, *,
                      refuse_non_css_frame: Callable[..., Any], select_frame: Callable[..., Any],
                      status_script: str) -> dict[str, Any]:
    """Observe the page's own pointer lock; never acquire it or change tab focus."""
    driver = session.driver
    refuse_non_css_frame(frame_selector)
    select_frame(driver, frame_selector)
    try:
        status = driver.execute_script(status_script)
    finally:
        driver.switch_to.default_content()
    session.pointer_locked = bool(status["locked"])
    return status


def validate_canvas_look(session: BrowserSession, selector: str, points: list[tuple[float, float]]) -> dict[str, Any]:
    """Refuse a whole planned path if any point is outside the unobscured top-level canvas."""
    driver = session.driver
    driver.switch_to.default_content()
    result = driver.execute_script("""
        if (document.pointerLockElement)
            return {ok: false, locked: true, error: 'canvas mode requires an unlocked pointer'};
        const matches = document.querySelectorAll(arguments[0]);
        if (matches.length !== 1 || matches[0].tagName !== 'CANVAS')
            return {ok: false, locked: false, error: 'selector must identify exactly one canvas'};
        const canvas = matches[0], r = canvas.getBoundingClientRect();
        for (const [x, y] of arguments[1]) {
            if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight ||
                x < r.left || x >= r.right || y < r.top || y >= r.bottom ||
                document.elementFromPoint(x, y) !== canvas)
                return {ok: false, locked: false, error: 'planned look point is outside or covered in canvas'};
        }
        return {ok: true, locked: false, width: innerWidth, height: innerHeight};
    """, selector, points)
    session.pointer_locked = bool(result.get("locked"))
    if not result.get("ok"):
        raise ValueError(result.get("error") or "Canvas look path refused")
    return {"width": result["width"], "height": result["height"]}


def dispatch_canvas_look_step(session: BrowserSession, selector: str, dx: float, dy: float, *,
                              validate: Callable[..., Any], dispatch: Callable[..., Any],
                              advance: Callable[..., Any]) -> None:
    """Validate the live canvas and deliver one bounded CDP delta to this tab."""
    x, y = session.pointer_x, session.pointer_y
    viewport = validate(session, selector, [(x, y), (x + dx, y + dy)])
    dispatch(session, "move", dx, dy, viewport, coordinate_mode="delta")
    advance(session)


def pointer_lock(
    action: str = "status",
    session_id: str = "default",
    selector: str | None = None,
    frame_selector: str | None = None,
    timeout_seconds: float = 2.0,
    *, get_session: Callable[..., BrowserSession], refuse_non_css_frame: Callable[..., Any],
    select_frame: Callable[..., Any], frame_map: Callable[..., Any], page_summary: Callable[..., Any],
    read_lock: Callable[..., dict[str, Any]], lock_script: str, status_script: str,
) -> dict[str, Any]:
    """Acquire, release, or read pointer lock for first-person style games.

    Owned browser profiles retain the existing acquisition path. Current Chrome
    reports native lock state but does not acquire or release the user's native pointer lock.
    """
    selected_action = action.strip().lower()
    if selected_action not in {"acquire", "release", "status"}:
        raise ValueError("action must be 'acquire', 'release', or 'status'")
    timeout = max(0.1, float(timeout_seconds))
    # Acquiring sends a real click, which is a coordinate: this call reads the
    # frame both ways and must not accept a locator only one of them can use.
    refuse_non_css_frame(frame_selector)
    session = get_session(session_id)
    with session.lock:
        driver = session.driver
        if session.profile_mode == "current" and selected_action in {"acquire", "release"}:
            # A real native lock is global to the active browser view. Never request
            # it or activate a current-profile tab on behalf of an agent.
            status = read_lock(session, frame_selector)
            already_unlocked = selected_action == "release" and not session.pointer_locked
            return {
                **page_summary(driver, session_id),
                "success": already_unlocked, "action": selected_action,
                "locked": session.pointer_locked, "element": status.get("element"),
                "frame_selector": frame_selector,
                "reason": None if already_unlocked else "current_profile_native_lock_untouched",
                "error": None if already_unlocked else "Current Chrome does not acquire or release native pointer lock",
                "note": "Current Chrome only observes native pointer lock. Use look mode='canvas' for bounded tab-local motion when unlocked.",
            }
        select_frame(driver, frame_selector)
        try:
            if selected_action == "acquire":
                rect = driver.execute_script(
                    "const t = arguments[0] ? document.querySelector(arguments[0])"
                    " : (document.querySelector('canvas') || document.body);"
                    "if (!t) return null;"
                    "const r = t.getBoundingClientRect();"
                    "return {x: r.x + r.width / 2, y: r.y + r.height / 2};",
                    selector,
                )
                if rect is None:
                    raise ValueError("No pointer lock target on this page")
        finally:
            driver.switch_to.default_content()
        if selected_action == "acquire":
            click_x, click_y = frame_map(driver, frame_selector).to_page(
                float(rect["x"]), float(rect["y"])
            )
            for event_type in ("mousePressed", "mouseReleased"):
                driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
                    "type": event_type, "x": click_x, "y": click_y, "button": "left",
                    "buttons": 1 if event_type == "mousePressed" else 0, "clickCount": 1,
                })
            # Measure the first relative move from this click.
            session.pointer_x, session.pointer_y = click_x, click_y
        select_frame(driver, frame_selector)
        try:
            if selected_action != "status":
                result = driver.execute_script(
                    lock_script, selector, selected_action
                )
                if not result.get("success"):
                    raise RuntimeError(result.get("error") or "Pointer lock failed")
            expected = selected_action == "acquire"
            deadline = time.monotonic() + timeout
            status = driver.execute_script(status_script)
            while (
                selected_action != "status"
                and bool(status["locked"]) is not expected
                and time.monotonic() < deadline
            ):
                time.sleep(0.05)
                status = driver.execute_script(status_script)
        finally:
            driver.switch_to.default_content()
        session.pointer_locked = bool(status["locked"])
        return {
            **page_summary(driver, session_id),
            "success": selected_action == "status" or session.pointer_locked is expected,
            "action": selected_action,
            "locked": session.pointer_locked,
            "element": status.get("element"),
            "frame_selector": frame_selector,
            "note": (
                "Use pointer coordinate_mode='relative' while locked; only "
                "movementX/movementY reach the game."
                if session.pointer_locked
                else None
            ),
        }
