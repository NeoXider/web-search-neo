"""Reap inactive browser sessions without starting a separate watcher process."""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_worker: threading.Thread | None = None
_stop = threading.Event()
# The host can close its own browser before the attached driver is released.
on_detach: Callable[[str, str, Any], None] | None = None


def start(ttl: float) -> None:
    global _worker
    if ttl <= 0:
        return
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_watch, args=(min(60, max(1, ttl / 4)),),
                                       name="wsn-idle", daemon=True)
            _worker.start()


def _watch(interval: float) -> None:
    from web_search_neo import browser_tools, mcp_compat

    while not _stop.wait(interval):
        try:
            if not mcp_compat.active_tool_calls():
                browser_tools._drop_idle_sessions(periodic=True)
        except Exception:
            logger.exception("Could not finish the idle browser sweep")


def stop() -> None:
    _stop.set()
