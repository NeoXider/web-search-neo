"""Is the page actually rendering? Throttling, measured and named.

Chrome slows a tab it thinks nobody looks at: a background tab or a minimised
window gets no animation frames at all, a covered or unfocused window may drop
to a frame a second. A game then loses key presses (its focus and input are
handled on frames that do not come) and screenshots show old frames - with no
warning anywhere. ``assess`` turns the measured requestAnimationFrame rate and
the document's visibility into ``throttled`` with a reason and a hint, and
``unthrottle`` asks Chrome to treat the tab as focused and active, then measures
again and says honestly whether that helped.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

# Below this a page that asked for frames is being held back by the browser:
# every display runs rAF at 30 Hz or more when a tab is visible and focused.
THROTTLED_BELOW_FPS = 20.0

STATE_SCRIPT = (
    "return {visibility: document.visibilityState, focused: document.hasFocus(),"
    " was_discarded: !!document.wasDiscarded};"
)

GAME_SAMPLE_SCRIPT = r"""
const duration = arguments[0]*1000, done = arguments[arguments.length-1];
const requested = performance.now();
let first = null, last = null, frames = 0, finished = false;
function finish(suspended) {
  if (finished) return;
  finished = true;
  clearTimeout(fallback);
  const intervals = Math.max(0, frames - 1);
  const elapsed = Math.max(1, suspended ? performance.now() - requested : last - first);
  const fps = (suspended ? frames : intervals) * 1000 / elapsed;
  done({frames, elapsed_ms: Math.round(elapsed), fps: Math.round(fps * 10) / 10,
        available: frames > 0, animation_suspended: suspended});
}
function tick(now) {
  if (finished) return;
  if (first === null) first = now;
  last = now;
  frames++;
  if (now - first >= duration) finish(false);
  else requestAnimationFrame(tick);
}
const fallback = setTimeout(() => finish(true), duration + 2000);
requestAnimationFrame(tick);
"""

SAMPLE_SCRIPT = r"""
const duration = arguments[0], done = arguments[arguments.length - 1];
const start = performance.now();
let frames = 0, finished = false;
const finish = () => { if (finished) return; finished = true;
  const elapsed = Math.max(1, performance.now() - start);
  done({frames, elapsed_ms: Math.round(elapsed), fps: Math.round(frames * 10000 / elapsed) / 10}); };
setTimeout(finish, duration + 50);
const tick = now => { frames += 1; if (now - start < duration) requestAnimationFrame(tick); };
requestAnimationFrame(tick);
"""


def page_state(driver: Any) -> dict[str, Any]:
    try:
        state = driver.execute_script(STATE_SCRIPT)
    except Exception:
        return {}
    return state if isinstance(state, dict) else {}


def sample_fps(driver: Any, seconds: float = 0.5) -> float | None:
    try:
        answer = driver.execute_async_script(SAMPLE_SCRIPT, max(100, int(seconds * 1000)))
    except Exception:
        return None
    return float(answer.get("fps")) if isinstance(answer, dict) and answer.get("fps") is not None else None


def assess(fps: float | None, state: dict[str, Any], render_mode: str = "normal") -> dict[str, Any]:
    """``{raf_fps, throttled, throttle_reason, visibility, focused, hint}``."""
    health: dict[str, Any] = {"raf_fps": fps, "visibility": state.get("visibility"),
                              "focused": state.get("focused")}
    if render_mode != "normal":
        return {**health, "throttled": None,
                "throttle_reason": f"render mode '{render_mode}' holds the frames itself"}
    if state.get("visibility") == "hidden" and (fps is None or fps < THROTTLED_BELOW_FPS):
        reason = "hidden"  # a background tab or a minimised window can suspend frames
    elif fps is not None and fps < THROTTLED_BELOW_FPS:
        reason = "occluded_or_background_window"
    else:
        return {**health, "throttled": False if fps is not None else None, "throttle_reason": None}
    return {**health, "throttled": True, "throttle_reason": reason, "hint": (
        "Chrome is holding this page's frames back, so a game drops input and screenshots "
        "lag. Try unthrottle operation=start on an owned current Chrome background tab. "
        "Check the measured RAF rate. The user can also choose to show the tab.")}


def health(driver: Any, fps: float | None, render_mode: str) -> dict[str, Any]:
    return assess(fps, page_state(driver), render_mode)


def unthrottle(driver: Any, render_mode: str = "normal") -> dict[str, Any]:
    """Ask Chrome to treat the tab as focused and active, then measure again."""
    before = assess(sample_fps(driver, 0.4), page_state(driver), render_mode)
    applied, refused = [], {}
    for method, params in (("Emulation.setFocusEmulationEnabled", {"enabled": True}),
                           ("Page.setWebLifecycleState", {"state": "active"})):
        try:
            driver.execute_cdp_cmd(method, params)
            applied.append(method)
        except Exception as exc:
            refused[method] = f"{type(exc).__name__}: {str(exc)[:160]}"
    time.sleep(0.2)
    after = assess(sample_fps(driver, 0.6), page_state(driver), render_mode)
    answer = {"success": True, "before": before, "after": after, "applied": applied,
              "still_throttled": after.get("throttled")}
    if refused:
        answer["refused"] = refused
    if after.get("throttled"):
        answer["note"] = ("Focus and lifecycle emulation did not bring the frames back. "
                          "Try unthrottle operation=start on an owned current Chrome background tab.")
    return answer


# Count genuine callbacks over a wall-clock observation window. Background tabs
# can stall JavaScript timers too, so the observer lives in the MCP process.
LEASE_SAMPLE_START = r"""
const key = arguments[0], duration = arguments[1];
const sample = {started: performance.now(), frames: 0, id: null};
globalThis[key] = sample;
function tick() {
  if (globalThis[key] !== sample) return;
  if (performance.now() - sample.started >= duration) {
    delete globalThis[key];
    return;
  }
  sample.frames++;
  sample.id = requestAnimationFrame(tick);
}
sample.id = requestAnimationFrame(tick);
return true;
"""

LEASE_SAMPLE_READ = r"""
const key = arguments[0], sample = globalThis[key];
if (!sample) return null;
cancelAnimationFrame(sample.id);
delete globalThis[key];
const elapsed = Math.max(1, performance.now() - sample.started);
return {frames: sample.frames, elapsed_ms: Math.round(elapsed),
        fps: Math.round(sample.frames * 10000 / elapsed) / 10};
"""


def observe_rendering(driver: Any, seconds: float = 0.6) -> dict[str, Any]:
    """Measure callbacks even when document timers are throttled or suspended."""
    key = f"__wsn_raf_observation_{uuid.uuid4().hex}"
    sample = None
    try:
        driver.execute_script(LEASE_SAMPLE_START, key, int(seconds * 1000) + 5000)
        time.sleep(seconds)
        sample = driver.execute_script(LEASE_SAMPLE_READ, key)
    except Exception:
        pass
    result = sample if isinstance(sample, dict) else {}
    fps = result.get("fps")
    state = page_state(driver)
    return {"raf_fps": fps, "frames": result.get("frames"),
            "elapsed_ms": result.get("elapsed_ms"),
            "visibility": state.get("visibility"), "focused": state.get("focused"),
            "throttled": fps < THROTTLED_BELOW_FPS if fps is not None else None}


def render_lease(driver: Any, operation: str, render_mode: str = "normal") -> dict[str, Any]:
    """Request a companion-owned bounded lease; never activate or show a tab."""
    if operation not in {"start", "stop", "status"}:
        raise ValueError(f"Unknown background rendering operation: {operation}")
    if not getattr(driver, "is_extension_bridge", False):
        return {"success": False, "operation": operation,
                "error": "Background rendering needs a current Chrome companion session."}
    if operation == "start" and render_mode != "normal":
        return {"success": False, "operation": operation,
                "error": "Background rendering needs normal render mode."}
    before = observe_rendering(driver) if operation == "start" else None
    result: dict[str, Any] = {"operation": operation, "tab_id": driver.tab_id}
    if before is not None:
        result["before"] = before
    try:
        lease = driver.bridge.request(f"renderLease.{operation}", {"tabId": driver.tab_id}, timeout=10.0)
        if not isinstance(lease, dict) or type(lease.get("active")) is not bool:
            raise RuntimeError("The companion returned no valid render lease state.")
    except Exception as exc:
        return {**result, "success": False, "error": str(exc),
                "hint": "Check the tab claim and companion support for background rendering."}
    result["lease"] = lease
    result["success"] = (operation == "status" or lease["active"] == (operation == "start"))
    if not result["success"]:
        result["error"] = f"The companion did not complete render lease {operation}."
    if operation == "start":
        after = observe_rendering(driver)
        result.update(after=after, still_throttled=after["throttled"],
                      rendering_verified=(not after["throttled"] if after["throttled"] is not None else None))
    return result
