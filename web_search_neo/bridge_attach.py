"""Attaching the debugger to a tab, as its own step with its own patience.

The companion attaches Chrome's debugger the first time a tab is asked to do
anything. On an idle machine that takes about a second; on one whose CPU and GPU
are busy with other work (a build, a render, a model) it was measured at over
twelve. It used to happen inside whatever command came first, so that command -
the capture subscription, then the first script - spent its ordinary ten or
fifteen second timeout on a step that has nothing to do with it, and the agent
was told the bridge had timed out when Chrome was only slow.

So a fresh session attaches explicitly and waits for it as long as a busy
machine needs. Every command after that runs with its usual timeout against a
tab that is already attached.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
import logging
import math
import os
import threading
import time
from typing import Any, Callable, Iterator

from web_search_neo.bridge_patience import Patience

DEFAULT_ATTACH_TIMEOUT = 60.0
_MIN_TIMEOUT, _MAX_TIMEOUT = 5.0, 600.0
_ADAPTIVE_MAX = 240.0
_PROGRESS_INTERVAL = 30.0
_override: ContextVar[float | None] = ContextVar("attach_timeout_seconds", default=None)
attach_progress: ContextVar[Callable[[str], None] | None] = ContextVar("attach_progress", default=None)
LOGGER = logging.getLogger("web_search_neo.bridge")


@contextmanager
def attach_limit(seconds: float | None) -> Iterator[None]:
    if seconds is None:
        yield
        return
    if not math.isfinite(seconds) or not _MIN_TIMEOUT <= seconds <= _MAX_TIMEOUT:
        raise ValueError("attach_timeout_seconds must be between 5 and 600")
    token = _override.set(seconds)
    try:
        yield
    finally:
        _override.reset(token)


async def run_with_attach_limit(seconds: float | None, fn: Callable[..., Any], *args: Any) -> Any:
    with attach_limit(seconds):
        return await asyncio.to_thread(fn, *args)


def _environment_timeout() -> float | None:
    try:
        seconds = float(os.environ["WSN_ATTACH_TIMEOUT"])
    except (KeyError, ValueError):
        return None
    return min(max(seconds, _MIN_TIMEOUT), _MAX_TIMEOUT) if math.isfinite(seconds) else None


def attach_timeout() -> float:
    """Seconds to wait for the debugger to attach (``WSN_ATTACH_TIMEOUT``, default 60)."""
    return _override.get() or _environment_timeout() or DEFAULT_ATTACH_TIMEOUT


def _report(message: str) -> None:
    LOGGER.info(message)
    if report := attach_progress.get():
        report(message)


class AttachWait(float):
    """Wait for one in-flight attach, with a liveness probe at each soft deadline."""

    def wait(self, answered: threading.Event, tab_id: int, probe: Callable[[float], Any]) -> None:
        started = time.monotonic()
        limit = float(self)
        adaptive = _override.get() is None and _environment_timeout() is None
        ceiling = _ADAPTIVE_MAX if adaptive else limit
        next_report = _PROGRESS_INTERVAL
        while True:
            elapsed = time.monotonic() - started
            if answered.wait(max(0.0, min(limit, next_report) - elapsed)):
                return
            elapsed = time.monotonic() - started
            if elapsed >= limit:
                if limit >= ceiling:
                    break
                try:
                    probe(min(5.0, ceiling - limit))
                except (RuntimeError, TimeoutError):
                    if answered.is_set():
                        return
                    raise TimeoutError(
                        f"Companion did not answer a read-only probe after {elapsed:.0f} s."
                    ) from None
                limit = min(limit + DEFAULT_ATTACH_TIMEOUT, ceiling)
                _report(f"Chrome is responding; still attaching debugger to tab {tab_id} (up to {limit:.0f} s).")
            elif elapsed >= next_report:
                _report(f"Still waiting for the Chrome debugger on tab {tab_id} ({elapsed:.0f} s).")
            if elapsed >= next_report:
                next_report = elapsed + _PROGRESS_INTERVAL
        raise TimeoutError(f"Attach wait reached its {limit:.0f} s limit.")


def attach_debugger(bridge: Any, tab_id: int, *, created: bool) -> dict[str, Any] | None:
    """Attach the debugger to ``tab_id`` now and return the companion's timing.

    ``created`` says the tab was opened for this session: if the attach never
    answers, nobody will use that tab, so it is closed rather than left behind
    as a blank orphan. A companion older than 1.30 does not know the command and
    attaches inside the first command it runs, so it is sent a trivial script
    with the same patience and ``None`` comes back instead of a timing.
    """
    timeout = AttachWait(attach_timeout())
    target = {"tabId": int(tab_id)}
    try:
        try:
            answer = bridge.request("debugger.attach", target, timeout=timeout)
        except Exception as exc:
            if isinstance(exc, TimeoutError) or "Unknown bridge method" not in str(exc):
                raise
            warm_up = {"expression": "1", "returnByValue": True}
            started = time.monotonic()
            bridge.request(
                "cdp.send", {**target, "method": "Runtime.evaluate", "params": warm_up}, timeout=timeout
            )
            # The warm-up is this companion's attach, so it is the same evidence of a slow Chrome.
            patience = getattr(bridge, "patience", None)
            if isinstance(patience, Patience):
                patience.note("debugger.attach", time.monotonic() - started)
            return None
    except TimeoutError as exc:
        if created:
            try:
                bridge.request("tabs.remove", target, timeout=5.0)
            except Exception:
                pass
        raise TimeoutError(
            f"Chrome did not attach its debugger to tab {tab_id}. {exc} "
            'If Chrome is busy with other work, retry the session action with "attach_timeout_seconds":240 '
            '(or raise WSN_ATTACH_TIMEOUT). If the companion is stalled, run web_info(topic="browser_status").'
        ) from exc
    return dict(answer) if isinstance(answer, dict) else None
