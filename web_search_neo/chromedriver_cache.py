"""Which cached chromedriver Selenium Manager left on this machine, for a launch or an attach."""

from __future__ import annotations

import json
import os
import re
from http.client import HTTPConnection
from pathlib import Path


def debugger_version(debugger_address: str) -> dict:
    host, port = debugger_address.rsplit(":", 1)
    connection = HTTPConnection(host, int(port), timeout=2)
    try:
        connection.request("GET", "/json/version")
        return json.loads(connection.getresponse().read())
    finally:
        connection.close()


def cached_for_debugger(debugger_address: str | None) -> Path | None:
    """Select a cached driver with the same Chrome major for reliable attach startup."""
    if not debugger_address:
        return None
    try:
        browser = str(debugger_version(debugger_address).get("Browser", ""))
        match = re.search(r"Chrome/([0-9]+)", browser)
        if not match:
            return None
        major = int(match.group(1))
    except Exception:
        return None
    cache_root = Path(
        os.getenv("SE_CACHE_PATH", str(Path.home() / ".cache" / "selenium"))
    ).expanduser()
    executable = "chromedriver.exe" if os.name == "nt" else "chromedriver"
    candidates: list[tuple[tuple[int, ...], Path]] = []
    for path in cache_root.glob(f"chromedriver/**/{executable}"):
        try:
            version = tuple(int(part) for part in path.parent.name.split("."))
        except ValueError:
            continue
        if version and version[0] == major and path.is_file():
            candidates.append((version, path))
    return max(candidates, default=((), None), key=lambda item: item[0])[1]


def latest_cached() -> Path | None:
    cache_root = Path(
        os.getenv("SE_CACHE_PATH", str(Path.home() / ".cache" / "selenium"))
    ).expanduser()
    executable = "chromedriver.exe" if os.name == "nt" else "chromedriver"
    candidates: list[tuple[tuple[int, ...], Path]] = []
    for path in cache_root.glob(f"chromedriver/**/{executable}"):
        try:
            version = tuple(int(part) for part in path.parent.name.split("."))
        except ValueError:
            continue
        if version and path.is_file():
            candidates.append((version, path))
    return max(candidates, default=((), None), key=lambda item: item[0])[1]
