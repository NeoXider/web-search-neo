"""MCP wrappers for the 1.19 actions, registered on the legacy tool server.

``main.py`` is a compatibility facade held to a size ratchet, so new wrappers
live here and ``register`` adds them to the same FastMCP instance main's action
table resolves tools on. Each wrapper is a plain async function that runs its
work off the event loop, exactly like the ones in main.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Literal

from web_search_neo import audit_actions, browser_tools, captcha_actions, captcha_aid, frame_capture
from web_search_neo import frame_health, node_actions, page_guards
from web_search_neo import env_actions, owned_parking, tab_actions
from web_search_neo.sessions import parking as current_parking


# The mode of a session opened without profile_mode (1.20: isolated, was current).
DEFAULT_NEW_SESSION_MODE = "isolated"


def _owned_session(session_id: str) -> Any:
    return browser_tools._get_session(session_id)


async def browser_dialogs(
    session_id: str = "default",
    policy: Literal["accept", "dismiss"] | None = None,
    prompt_text: str | None = None,
    clear: bool = False,
) -> dict[str, Any]:
    """Read logged alert/confirm/prompt dialogs; set how the next ones are answered.

    policy='accept' makes confirm() return true and prompt() return prompt_text;
    'dismiss' (the default) returns false/null. Applies to this document and later ones.
    """
    def run() -> dict[str, Any]:
        session = _owned_session(session_id)
        with session.lock:
            return {"session_id": session_id,
                    **page_guards.dialogs_action(session, policy, prompt_text, clear)}
    return await asyncio.to_thread(run)


async def browser_downloads(session_id: str = "default", wait_seconds: float = 0.0) -> dict[str, Any]:
    """List files this session's browser downloaded (its own folder, never ~/Downloads)."""
    def run() -> dict[str, Any]:
        return {"session_id": session_id,
                **page_guards.downloads_action(_owned_session(session_id), wait_seconds)}
    return await asyncio.to_thread(run)


def inherited_open_options(session_id: str, profile_mode: str | None, profile_id: str | None,
                           debugger_address: str | None, current_tab_id: int | None = None,
                           persist: bool | None = None) -> dict[str, Any]:
    """``open`` without profile_mode keeps an existing session's browser (else isolated).

    Before, the wrapper's default 'current' made a second open of a temporary or
    isolated session fail with "different browser/profile options". Since 1.20 a
    new session opens ``isolated``: driving the user's own Chrome is opt-in.
    ``persist=true`` without a mode continues what is parked under the session_id
    in its own mode (a parked tab of the user's Chrome: ``current``; a parked
    temporary/isolated browser: that mode). With nothing parked, a new session
    must name its mode - ``current`` keeps a tab of the user's Chrome,
    ``isolated``/``temporary`` keeps the server's browser - because guessing the
    user's Chrome is exactly what 1.20 stopped doing.
    """
    with browser_tools._sessions_lock:
        session = browser_tools._sessions.get(session_id)
    if profile_mode is None and session is not None:
        return {"profile_mode": session.profile_mode,
                "profile_id": profile_id if profile_id is not None else session.profile_id,
                "debugger_address": debugger_address if debugger_address is not None else session.debugger_address}
    if profile_mode is None and persist is not False and current_tab_id is None:
        parked = owned_parking.read(session_id)  # a parked owned browser keeps its own mode
        if parked and parked.get("profile_mode") in owned_parking.OWNED_MODES:
            profile_mode = str(parked["profile_mode"])
        elif current_parking.lookup(session_id):
            if persist is not True:
                raise ValueError("This name belongs to parked current Chrome work; use reattach explicitly "
                                 "or choose another session_id instead of changing its profile.")
            profile_mode = "current"
        elif persist is True and not debugger_address and not profile_id:
            raise ValueError(
                f"persist=true on the new session '{session_id}' needs profile_mode: 'current' keeps a tab of "
                "the user's Chrome open after this server exits, 'isolated' (or 'temporary') keeps the "
                "server's own browser. Nothing is parked under this session_id to continue.")
    if profile_mode is None:  # an option that only one mode has names that mode
        # current_tab_id exists only for the user's Chrome.
        profile_mode = ("current" if current_tab_id is not None else "attach" if debugger_address
                        else "persistent" if profile_id else DEFAULT_NEW_SESSION_MODE)
    return {"profile_mode": profile_mode, "profile_id": profile_id,
            "debugger_address": debugger_address}


async def browser_navigate(
    url: str,
    session_id: str = "default",
    timeout_seconds: float = 20.0,
) -> dict[str, Any]:
    """Navigate an open session to a URL, keeping its browser, profile and options."""
    def run() -> dict[str, Any]:
        session = _owned_session(session_id)
        if session.profile_mode == "current":
            normalized = browser_tools.validate_http_url(url)
            with session.lock:
                browser_tools._reset_session_runtime_state(session)
                session.driver.get(normalized)
                browser_tools._wait_until_ready(session.driver, timeout_seconds)
                summary = browser_tools._page_summary(session.driver, session_id)
                browser_tools._remember_parked(session_id, session)
                return {**summary, "profile_mode": "current", "headless": False,
                        "window_mode": "visible", "current_tab_id": session.current_tab_id}
        size: dict[str, int] = {}
        if session.profile_mode not in {"current", "attach"}:  # keep the viewport it has
            with session.lock:
                box = session.driver.execute_script("return [innerWidth, innerHeight]") or []
            if len(box) == 2 and all(isinstance(n, (int, float)) and n > 0 for n in box):
                size = {"width": int(box[0]), "height": int(box[1])}
        return browser_tools.open_page(
            url, session_id=session_id, timeout_seconds=timeout_seconds, **size,
            profile_mode=session.profile_mode, headless=None if session.profile_mode == "current" else session.headless,
            profile_id=session.profile_id, debugger_address=session.debugger_address,
            tab_group=session.tab_group or browser_tools.DEFAULT_TAB_GROUP,
            label_tab=session.label_tab,
        )
    return await asyncio.to_thread(run)


def image_to_viewport(session_id: str, x: float, y: float, end_x: float | None = None,
                      end_y: float | None = None, frame_selector: str | None = None,
                      ) -> tuple[float, float, float | None, float | None]:
    """pointer coordinate_space='image': last capture's pixels -> viewport CSS pixels."""
    if frame_selector:
        raise ValueError("coordinate_space='image' works on the top document's viewport; with "
                         "frame_selector give frame-local CSS pixels (coordinate_space='viewport').")
    session = _owned_session(session_id)
    x, y = frame_capture.to_viewport(session, x, y)
    if end_x is not None and end_y is not None:
        end_x, end_y = frame_capture.to_viewport(session, end_x, end_y)
    return x, y, end_x, end_y


async def browser_wait_frames(session_id: str = "default", frames: int = 2) -> dict[str, Any]:
    """Let `frames` animation frames render (1-120), e.g. between a click and keys.

    A game applies focus and input on its next frames; keys sent before those
    frames are lost. raf_stalled=true means the page renders no frames at all
    (see frame_health / unthrottle).
    """
    def run() -> dict[str, Any]:
        session = _owned_session(session_id)
        with session.lock:
            waited = frame_capture.wait_frames(session.driver, max(1, int(frames))) or {}
            if waited.get("raf_stalled"):
                waited["frame_health"] = frame_health.health(session.driver, None, session.render_mode)
        return {"success": not waited.get("raf_stalled"), "session_id": session_id, **waited}
    return await asyncio.to_thread(run)


async def browser_unthrottle(
    session_id: str = "default",
    operation: Literal["legacy", "start", "stop", "status"] = "legacy",
) -> dict[str, Any]:
    """Measure Chrome RAF. For current Chrome, start/stop/status manage an opt-in 120s background render lease."""
    def run() -> dict[str, Any]:
        session = _owned_session(session_id)
        with session.lock:
            if operation == "legacy":
                return {"session_id": session_id, **frame_health.unthrottle(session.driver, session.render_mode)}
            return {"session_id": session_id,
                    **frame_health.render_lease(session.driver, operation, session.render_mode)}
    return await asyncio.to_thread(run)


async def browser_look(
    dx: float,
    dy: float,
    session_id: str = "default",
    steps: int = 8,
    duration_ms: int = 160,
    frame_selector: str | None = None,
) -> dict[str, Any]:
    """Turn a pointer-locked (FPS) camera smoothly: dx/dy split over `steps` relative moves.

    One big jump arrives as one event, which many engines clamp per frame; a
    series spread over duration_ms reads like a hand on a mouse. The sum of the
    moves is exactly dx/dy. Acquire the lock first (pointer_lock acquire).
    """
    def run() -> dict[str, Any]:
        count = max(1, min(int(steps), 60))
        pause = max(0.0, min(float(duration_ms), 5000.0)) / 1000.0 / count
        sent_x = sent_y = 0.0
        started = time.monotonic()
        for index in range(1, count + 1):
            step_x = round(float(dx) * index / count) - sent_x
            step_y = round(float(dy) * index / count) - sent_y
            if step_x or step_y:
                browser_tools.pointer_action("move", step_x, step_y, session_id=session_id,
                                             coordinate_mode="relative", include_summary=False,
                                             frame_selector=frame_selector)
                sent_x, sent_y = sent_x + step_x, sent_y + step_y
            if index < count and pause:
                time.sleep(pause)
        session = _owned_session(session_id)
        return {"success": True, "session_id": session_id, "moved_x": sent_x, "moved_y": sent_y,
                "steps": count, "elapsed_ms": round((time.monotonic() - started) * 1000),
                "pointer_locked": bool(session.pointer_locked)}
    return await asyncio.to_thread(run)


async def captcha_challenge(page_url: str = "", aid: str | None = None, site_aid: bool = False) -> dict[str, Any]:
    """Name a captcha challenge; site_aid reads the app id the site publishes."""
    return await asyncio.to_thread(_captcha_challenge, page_url, aid, site_aid)


async def captcha_answer(page_url: str = "", aid: str | None = None,
                         boxes: list[list[int]] | None = None) -> dict[str, Any]:
    """Answer the captcha challenge this session just read; boxes are picture pixels, in click order."""
    return await asyncio.to_thread(
        captcha_actions.captcha_answer, page_url, aid=aid,
        boxes=[tuple(b) for b in boxes] if boxes else None)


def _captcha_challenge(page_url: str, aid: str | None, site_aid: bool) -> dict[str, Any]:
    if site_aid:
        return captcha_aid.captcha_aid(page_url)
    return captcha_actions.captcha_read(page_url, aid=aid)


ACTION_SPECS = (
    ("navigate", browser_navigate, "session", "Go to a URL in an open session, keeping its browser and profile."),
    ("dialogs", browser_dialogs, "page", "Read alert/confirm/prompt texts; accept or dismiss the next ones."),
    ("downloads", browser_downloads, "page", "List files the session downloaded into its own folder."),
    ("wait_frames", browser_wait_frames, "game", "Let N animation frames render, e.g. between a click and keys."),
    ("unthrottle", browser_unthrottle, "game", "Measure RAF; operation start/stop/status controls a 120s background render lease for current Chrome."),
    ("look", browser_look, "game", "Turn a pointer-locked camera smoothly by dx/dy in steps."),
    # 1.27.0: one entry, two readings - the challenge's own kind, or the id the site publishes.
    # `verify` stays off the contract: spending an answer needs a sure measurement first, so
    # captcha_actions.captcha_verify is reached through web_action only when you ask for it.
    ("captcha_challenge", captcha_challenge, "page", "Name the captcha challenge; site_aid=true reads its id."),
    # 1.28: the answer half, so a measured puzzle can be answered without re-reading a new one.
    ("captcha_answer", captcha_answer, "page",
     "Answer the challenge just read: boxes are [x,y,w,h] in picture pixels, clicked in order."),
) + audit_actions.ACTION_SPECS + tab_actions.ACTION_SPECS  # 1.20: site checks; tabs of Selenium sessions
ACTION_SPECS += node_actions.ACTION_SPECS  # other computers on the LAN (node=)
# 2026-10-24: a page as an RL environment for policies that output action probabilities.
ACTION_SPECS += (("env", env_actions.browser_env, "game", "RL env: step a page by name, index or probs."),)


def register(server: Any, facade: Any = None) -> None:
    """Register the wrappers as tools on ``server`` (main's legacy FastMCP).

    ``facade`` is main's own module: test_run replays its steps through that
    module's dispatcher, and main may be running as ``__main__``.
    """
    for _name, wrapper, _group, _summary in ACTION_SPECS:
        server.tool()(wrapper)
    server.tool()(node_actions.browser_nodes)  # the `nodes` web_info topic
    if facade is not None:
        audit_actions.bind(facade)
        node_actions.bind(facade)


__all__ = ["ACTION_SPECS", "browser_dialogs", "browser_downloads", "browser_look", "browser_navigate",
           "browser_unthrottle", "browser_wait_frames", "captcha_answer", "captcha_challenge",
           "image_to_viewport", "inherited_open_options", "register"]
