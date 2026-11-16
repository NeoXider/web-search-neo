"""Token-bound owner transitions and driver recovery, with injected runtime operations."""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable

from web_search_neo.sessions import owned_profiles


def processes_stopped(record: dict[str, Any], alive: Callable, started: Callable) -> bool:
    if record.get("launch_pending"):
        return False  # old published PIDs cannot prove a newer constructor stopped
    if not record.get("webdriver_session_id"):
        return not record.get("launch_started")  # an unpublished constructor is an unknown state
    for label in ("driver", "chrome"):
        pid, stamp = record.get(f"{label}_pid"), record.get(f"{label}_started")
        if not pid:
            return False
        if alive(pid):
            actual = started(pid)
            if not stamp or actual is None or actual == stamp:
                return False
    return True


def acquire(record: dict[str, Any], owner: dict[str, Any], token: str, claim: Callable,
            owner_alive: Callable) -> dict[str, Any]:
    def take(current: dict[str, Any]) -> dict[str, Any] | None:
        if current.get("token") != record.get("token") or current.get("state") == "retiring":
            return None
        active = current.get("state") in {"live", "launching"} and owner_alive(current)
        if active and (current.get("state") == "launching" or current.get("owner_pid") != owner["owner_pid"]):
            return None
        return {"state": "launching", "token": token, **owner, "updated_at": time.time()}
    claimed = claim(record["session_id"], take)
    if claimed is None:
        raise ValueError("Owned session changed or another owner is launching it; try discovery again")
    return claimed


def parked(record: dict[str, Any], claim: Callable) -> bool:
    return claim(record["session_id"], lambda current: {
        "state": "parked", "owner_pid": None, "owner_started": None, "updated_at": time.time()
    } if current.get("token") == record.get("token") else None) is not None


def driver(record: dict[str, Any], answers: Callable, resume: Callable, create: Callable,
           stopped: Callable) -> tuple[Any, bool]:
    if record.get("durable_profile"):
        owned_profiles.validate(record)
    if answers(record):
        return resume(record), False
    if not record.get("durable_profile"):
        raise ValueError("The legacy browser is gone and has no marked durable profile")
    if not stopped(record):
        raise ValueError("The recorded browser is not proven stopped; its profile was left alone")
    instance = create(headless=bool(record.get("headless", True)), profile_mode=record["profile_mode"],
                      owned_profile=record)
    return instance, True


def driver_fields(record: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    if record.get("launch_pending") not in (None, record.get("token")):
        raise ValueError("Another unpublished launch generation cannot be acknowledged")
    if record.get("durable_profile") and fields.get("profile_dir"):
        if Path(fields["profile_dir"]).resolve() != Path(record["profile_dir"]).resolve():
            raise ValueError("Chrome returned a different profile; owned record was not replaced")
    if record.get("durable_profile"):
        fields = {**fields, "profile_dir": record["profile_dir"], "launch_pending": None}
    return fields
