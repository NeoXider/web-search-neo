"""Release idle owned browser processes without shortening durable profile retention."""
from __future__ import annotations

import hashlib
import logging
import os
import re
import sys
import time
from typing import Any, Callable
import uuid

from web_search_neo import process_probe
from web_search_neo.sessions import owned_profiles, parking, process_tree

logger = logging.getLogger(__name__)


def due(row: dict[str, Any], now: float, *, selected: bool = False, idle_for: float = 0) -> bool:
    """Only newly opted-in headless profiles. A missing policy is a legacy explicit promise."""
    ttl = 60.0 if selected else row.get("browser_idle_ttl")
    url = row.get("executor_url")
    match = re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})", url) if isinstance(url, str) else None
    return (row.get("kind") == "owned" and row.get("state") == "parked"
            and row.get("profile_mode") in {"isolated", "temporary"} and row.get("headless") is True
            and row.get("durable_profile") is True and not row.get("launch_pending")
            and not row.get("profile_retirement_verified") and bool(row.get("webdriver_session_id"))
            and type(ttl) in (float, int) and 0 < ttl < float("inf") and parking.is_fresh(row, now)
            and max(now - row["updated_at"], idle_for) >= ttl and bool(row.get("token"))
            and match is not None and int(match[1]) <= 65535)


def _proven_pair(row: dict[str, Any]) -> bool:
    if not all(process_probe.same_process(row.get(k + "_pid"), row.get(k + "_started"))
               for k in ("driver", "chrome")):
        return False
    if sys.platform == "win32":
        return process_tree.chrome_child(row["driver_pid"], row["driver_started"]) == (
            row["chrome_pid"], row["chrome_started"])
    return any(pid == row["chrome_pid"] and "chrome" in name.lower() and "driver" not in name.lower()
               for pid, name in process_probe.children(row["driver_pid"]))


def release(row: dict[str, Any], *, claim: Callable, owner_alive: Callable, stop: Callable,
            stopped: Callable, selected: bool = False, idle_for: float = 0) -> bool:
    """Take an exclusive owner lease without extending storage TTL, even after a crash."""
    if not due(row, time.time(), selected=selected, idle_for=idle_for) or owner_alive(row):
        return False
    try:
        # Never change even the token for a broken marker or an unverified process.
        owned_profiles.validate(row)
        if not _proven_pair(row):
            return False
    except (OSError, ValueError):
        return False
    session_id, token = row["session_id"], uuid.uuid4().hex

    def take(current: dict[str, Any]) -> dict[str, Any] | None:
        if (current != row or not due(current, time.time(), selected=selected, idle_for=idle_for)
                or owner_alive(current)):
            return None
        # Recovery and explicit close already refuse a launching owner. If this
        # helper dies the normal owner-loss path makes the profile recoverable.
        return {"state": "launching", "owner_pid": os.getpid(),
                "owner_started": process_probe.started_at(os.getpid()), "token": token}

    claimed = claim(session_id, take)
    if claimed is None:
        return False
    changes: dict[str, Any] = {"state": "parked", "owner_pid": None, "owner_started": None}
    try:
        owned_profiles.validate(claimed)
        if _proven_pair(claimed):
            stop(claimed)
            if stopped(claimed):
                # Prevent a later reattach from probing a recycled driver port.
                changes["executor_url"] = None
    except (OSError, ValueError):
        logger.warning("Parked browser ownership could not be verified; retaining its profile")
    finally:
        parked = claim(session_id, lambda current: changes if current.get("token") == token
                       and current.get("state") == "launching" else None)
    return bool(parked and parked.get("executor_url") is None)


def command(args: list[str], rows: list[dict[str, Any]], owner_alive: Callable, suspend: Callable) -> int:
    """Local operator opt-in, one exact parked generation. No names or profile paths in output."""
    for row in rows:
        if not due(row, time.time(), selected=True) or owner_alive(row):
            continue
        seal = hashlib.sha256(repr(tuple(row.get(k) for k in (
            "session_id", "token", "updated_at", "marker_id", "driver_pid", "driver_started",
            "chrome_pid", "chrome_started"))).encode()).hexdigest()
        if len(args) == 2 and args[1] != seal:
            continue
        try:
            owned_profiles.validate(row)
            if not _proven_pair(row):
                continue
            if len(args) == 1:
                print(seal, row["profile_mode"], "driver", row["driver_pid"], "chrome", row["chrome_pid"],
                      "parked_seconds", int(time.time() - row["updated_at"]))
            elif suspend(row, selected=True):
                print("browser_stopped profile_retained")
                return 0
        except (OSError, ValueError):
            continue
    if len(args) == 1:
        return 0
    print("not_suspended")
    return 1
