"""Bounded, explicitly marked owned profiles; the registry token is the authority."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Any, Callable
import uuid

from web_search_neo.sessions import parking

MARKER_NAME = ".wsn-owned.json"
MARKER_BYTES = 4096
MAX_PROFILES = 64


def profile_root() -> Path:
    configured = os.getenv("WEB_SEARCH_NEO_PROFILE_ROOT")
    if configured:
        return Path(configured).expanduser().absolute()
    if os.getenv("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "WebSearchNeo" / "profiles"
    return Path.home() / ".web-search-neo" / "profiles"


def persistent_profile_dir(profile_id: str) -> Path:
    """Existing persistent-mode path policy; its caller validates the public profile id."""
    path = (profile_root() / profile_id).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def path_for(session_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", session_id):
        raise ValueError("Invalid owned profile session name")
    return profile_root() / "owned" / hashlib.sha256(session_id.encode()).hexdigest()


def identity(session_id: str) -> dict[str, Any]:
    return {"durable_profile": True, "profile_dir": str(path_for(session_id)),
            "marker_id": uuid.uuid4().hex}


def _no_redirect(path: Path) -> None:
    try:
        attrs = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(attrs.st_mode) or getattr(attrs, "st_file_attributes", 0) & 0x400:
        raise ValueError("Owned profile path contains a symlink or junction")
    if not stat.S_ISDIR(attrs.st_mode):
        raise ValueError("Owned profile path is not a directory")


def _path(record: dict[str, Any]) -> Path:
    if not record.get("durable_profile") or record.get("profile_mode") not in {"temporary", "isolated"}:
        raise ValueError("This is not an owned durable browser profile")
    root = profile_root()
    wanted = path_for(str(record.get("session_id") or ""))
    supplied = Path(str(record.get("profile_dir") or "")).absolute()
    for path in (root, root / "owned", wanted):
        _no_redirect(path)
    canonical_root, canonical = root.resolve(), supplied.resolve()
    parts = [part.casefold() for part in canonical.parts]
    if any(parts[i:i + 2] in (["chrome", "user data"], ["edge", "user data"])
           for i in range(len(parts) - 1)):
        raise ValueError("The user's browser data directory is never an owned profile")
    if supplied != wanted or canonical != wanted.resolve() or not canonical.is_relative_to(canonical_root / "owned"):
        raise ValueError("Owned profile escaped its exact configured hash directory")
    return wanted


def _current(record: dict[str, Any], every: dict[str, dict[str, Any]]) -> None:
    current = every.get(str(record.get("session_id") or ""))
    fields = ("token", "marker_id", "profile_dir", "durable_profile")
    if not record.get("token") or not current or any(current.get(key) != record.get(key) for key in fields):
        raise ValueError("Owned profile registry token or identity changed; nothing was touched")


def _marker(path: Path, record: dict[str, Any]) -> None:
    marker = path / MARKER_NAME
    attrs = marker.lstat()
    if (not stat.S_ISREG(attrs.st_mode) or attrs.st_size > MARKER_BYTES
            or getattr(attrs, "st_file_attributes", 0) & 0x400):
        raise ValueError("Owned profile marker must be a regular file of at most 4 KiB")
    with marker.open("rb") as source:
        payload = source.read(MARKER_BYTES + 1)
    if len(payload) > MARKER_BYTES:
        raise ValueError("Owned profile marker exceeds 4 KiB")
    try:
        saved = json.loads(payload)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError("Owned profile marker is not valid JSON") from exc
    if (not isinstance(saved, dict) or type(saved.get("v")) is not int or saved["v"] != 1
            or saved.get("session") != record.get("session_id")
            or saved.get("marker_id") != record.get("marker_id")
            or not re.fullmatch(r"[a-f0-9]{32}", str(saved.get("marker_id") or ""))):
        raise ValueError("Owned profile marker does not match its registry identity")


def prepare(record: dict[str, Any]) -> str:
    """Create only the reserved profile, under the same lock that excludes a new owner."""
    def create(every: dict[str, dict[str, Any]]) -> str:
        _current(record, every)
        path = _path(record)
        if path.exists() and not (path / MARKER_NAME).exists():
            raise ValueError("An unmarked existing profile was retained; it is not adopted by directory discovery")
        path.mkdir(parents=True, exist_ok=True)
        _path(record)
        marker = path / MARKER_NAME
        if not marker.exists():
            with marker.open("x", encoding="utf-8") as target:
                json.dump({"v": 1, "session": record["session_id"], "marker_id": record["marker_id"]}, target)
        _marker(path, record)
        return str(path)
    return parking.transact(create, parking.owned_registry_path())


def validate(record: dict[str, Any], *, for_launch: bool = False) -> str:
    def check(every: dict[str, dict[str, Any]]) -> str:
        _current(record, every)
        if for_launch and (every[record["session_id"]].get("state") != "launching"
                           or every[record["session_id"]].get("owner_pid") != os.getpid()):
            raise ValueError("Only the current launching owner may open this profile")
        if for_launch:
            every[record["session_id"]]["launch_started"] = True
            every[record["session_id"]]["launch_pending"] = record["token"]
        path = _path(record)
        _marker(path, record)
        return str(path)
    return parking.transact(check, parking.owned_registry_path())


def begin_removal(record: dict[str, Any]) -> dict[str, Any]:
    """Verify the marker once and remember that this profile is safe to delete.

    The marker proves that a directory was ours when it was created. A deletion
    that fails halfway (a Chrome helper still holds a file) must be finishable
    by the next watchdog pass even if the marker was already gone; the flag
    kept in the registry records that the exact expected directory, token and
    marker all matched when retirement began.
    """
    def mark(every: dict[str, dict[str, Any]]) -> dict[str, Any]:
        _current(record, every)
        current = every[record["session_id"]]
        if current.get("state") != "retiring":
            raise ValueError("Owned profile is not held for retirement")
        path = _path(record)
        if not current.get("profile_retirement_verified"):
            if path.exists():
                _marker(path, record)
            current["profile_retirement_verified"] = True
        return dict(current, session_id=record["session_id"])
    return parking.transact(mark, parking.owned_registry_path())


def _delete_before_marker(path: Path) -> None:
    """Delete everything inside an owned profile except its marker.

    Keeping the marker until every other entry is gone makes a half-finished
    removal retryable: if it fails on a locked file the next pass still has its
    proof, and a marker that never validated is never accepted.
    """
    for child in path.iterdir():
        if child.name == MARKER_NAME:
            continue
        if child.is_symlink() or (hasattr(child, "is_junction") and child.is_junction()):
            child.unlink()
        elif child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def remove(record: dict[str, Any], stopped: Callable) -> None:
    """Only a current retirement token and verified profile authorize deletion."""
    def delete(every: dict[str, dict[str, Any]]) -> None:
        _current(record, every)
        current = every[record["session_id"]]
        if current.get("state") != "retiring":
            raise ValueError("Owned profile is not held for retirement")
        path = _path(record)
        if not stopped(record):
            raise ValueError("Owned profile process death could not be verified")
        if not path.exists():
            return
        marker = path / MARKER_NAME
        if marker.exists() or marker.is_symlink():
            _marker(path, record)
        elif not current.get("profile_retirement_verified"):
            raise ValueError("Owned profile marker is missing and retirement was not verified")
        _delete_before_marker(path)
        if not stopped(record):
            raise ValueError("Owned profile process death could not be verified")
        if marker.exists() or marker.is_symlink():
            marker.unlink()
        path.rmdir()
    parking.transact(delete, parking.owned_registry_path())
