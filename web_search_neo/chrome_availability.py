"""Passive Chrome diagnosis and explicit startup of the user's normal profile."""

from __future__ import annotations

import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Literal

from web_search_neo.bridge_auth import token_path
from web_search_neo.process_probe import popen_detached
from web_search_neo.sessions.file_lock import exclusive
from web_search_neo.sessions.process_tree import windows_table

WindowMode = Literal["normal", "minimized", "hidden"]
FORBID_CURRENT_ENV = "WSN_FORBID_CURRENT_PROFILE"
LAUNCH = '{"action":"launch_chrome"}'
SETUP = '{"action":"setup_current_chrome"}'


def current_profile_forbidden() -> bool:
    return os.environ.get(FORBID_CURRENT_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def chrome_running() -> bool | None:
    """Return None if the OS process list could not be read."""
    if sys.platform == "win32":
        processes = windows_table()
        return None if processes is None else any(name.lower() == "chrome.exe" for _, name in processes.values())
    command = ["pgrep", "-x", "Google Chrome" if sys.platform == "darwin" else "chrome|google-chrome"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode in (0, 1):
        return result.returncode == 0
    return None


# Chrome is closed: the agent picks one of these (or asks the user which one) instead of failing the task.
CLOSED_CHOICES = [
    {"action": "launch_chrome", "window_mode": "hidden",
     "why": "start the user's signed-in Chrome hidden, no window appears (default)"},
    {"action": "launch_chrome", "window_mode": "normal",
     "why": "open a visible Chrome window for the user (when they want to watch or take over)"},
    {"action": "open", "profile_mode": "current", "auto_launch": True,
     "why": "the same open, starting hidden Chrome on the way"},
    {"action": "open", "profile_mode": "temporary",
     "why": "a separate browser without the user's sign-ins (public pages, local builds)"},
]


def unavailable(port: int, running: bool | None) -> dict[str, Any]:
    if running is False:
        return {"state": "chrome_not_running", "choices": CLOSED_CHOICES, "message": (
            f"Chrome is closed. Start it hidden with {LAUNCH} (signed-in profile, no window), "
            '{"action":"launch_chrome","window_mode":"normal"} for a visible window, or retry this open with '
            '"auto_launch":true; profile_mode "temporary" needs no Chrome but has no sign-ins. '
            "If the user may want to see the browser, ask them which."
        )}
    if running is True:
        return {"state": "companion_disconnected", "message": (
            f"Chrome is running, but the companion is not connected on port {port}. Run {SETUP}."
        )}
    return {"state": "chrome_process_unknown", "message": (
        f"The companion is disconnected on port {port}; Chrome process status is unknown. Run {SETUP}."
    )}


def companion_health(bridge: Any, status: dict[str, Any], probe_timeout: float = 2.0) -> dict[str, Any]:
    if not status.get("connected"):
        return unavailable(status.get("port", 8765), chrome_running())
    window_count = None
    try:
        try:
            answer = bridge.request("runtime.health", timeout=probe_timeout)
            if isinstance(answer, dict):
                window_count = answer.get("normal_windows")
        except RuntimeError as exc:
            # Older workers check Take over before recognizing the command.
            if not any(reason in str(exc) for reason in ("Unknown bridge method", "The user took over")):
                raise
            bridge.request("tabs.list", timeout=probe_timeout)
    except (TimeoutError, RuntimeError) as exc:
        if not bridge.status(0).get("connected"):
            return unavailable(status.get("port", 8765), chrome_running())
        return {"state": "companion_unresponsive", "message": (
            f"Chrome companion is connected on port {status.get('port', 8765)} but its health probe "
            f"failed within {probe_timeout:g} s. If it stays stuck, reload the companion at chrome://extensions."
        ), "probe_error": str(exc)}
    message = "Chrome companion is responding."
    if window_count == 0:
        message += " Open a normal Chrome window before opening an agent tab."
    return {"state": "ready", "message": message, "normal_windows": window_count}


def chrome_executable() -> str | None:
    if sys.platform == "win32":
        import winreg

        key = r"Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                path = Path(winreg.QueryValue(root, key).strip('"'))
                if path.is_file():
                    return str(path)
            except OSError:
                continue
        candidates = [
            Path(os.environ[var]) / "Google/Chrome/Application/chrome.exe"
            for var in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)") if os.environ.get(var)
        ]
        return next((str(path) for path in candidates if path.is_file()), None) or shutil.which("chrome.exe")
    if sys.platform == "darwin":
        app = "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        return next((str(path) for path in (Path("/") / app, Path.home() / app) if path.is_file()), None)
    return shutil.which("google-chrome") or shutil.which("google-chrome-stable")


def _spawn(executable: str, window_mode: WindowMode) -> None:
    command = [executable]
    windows = sys.platform == "win32"
    kwargs: dict[str, Any] = {}
    if windows and window_mode == "minimized":
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 7  # SW_SHOWMINNOACTIVE
        kwargs["startupinfo"] = startup
    if window_mode == "hidden":
        command.append("--no-startup-window")
    popen_detached(command, windows=windows, windows_flags=subprocess.DETACHED_PROCESS if windows else 0,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kwargs)


def _launch_error(state: str, message: str, port: int) -> dict[str, Any]:
    return {"success": False, "launched": False, "state": state, "message": message,
            "error": message, "port": port}


def _only_headless_windows() -> bool:
    """Distinguish isolated game browsers from the companion's normal Chrome."""
    if sys.platform != "win32":
        return False
    script = (
        "$all = @(Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" -ErrorAction Stop); "
        "$roots = @($all | Where-Object { $_.CommandLine -notmatch ' --type=' }); "
        "if ($roots.Count -and !($roots | Where-Object { "
        "$_.CommandLine -notmatch ' --headless(=| |$)' -or $_.CommandLine -notmatch ' --user-data-dir=' "
        "})) { 'headless' }"
    )
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                capture_output=True, timeout=4, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.strip() == b"headless"


def _start_default_profile(window_mode: WindowMode) -> None:
    if window_mode == "minimized" and sys.platform != "win32":
        raise ValueError('Minimized startup is available on Windows; use window_mode="normal" or "hidden".')
    executable = chrome_executable()
    if executable is None:
        raise FileNotFoundError("Google Chrome executable was not found.")
    _spawn(executable, window_mode)


def ensure_browser(bridge: Any, window_mode: WindowMode, wait_seconds: float) -> dict[str, Any]:
    if current_profile_forbidden():
        raise ValueError(f"{FORBID_CURRENT_ENV} disables launching the user's Chrome.")
    if not math.isfinite(wait_seconds) or not 1 <= wait_seconds <= 180:
        raise ValueError("wait_seconds must be between 1 and 180")
    if window_mode not in {"normal", "minimized", "hidden"}:
        raise ValueError("window_mode must be normal, minimized or hidden")

    deadline = time.monotonic() + wait_seconds
    status = bridge.status(0)
    port = status.get("port", 8765)
    launched = False
    if not status.get("connected"):
        try:
            with exclusive(token_path().with_name("chrome-launch"), timeout=max(0.0, deadline - time.monotonic())):
                status = bridge.status(0)
                if not status.get("connected") and (
                    chrome_running() is False or (window_mode in {"hidden", "minimized"} and _only_headless_windows())
                ):
                    _start_default_profile(window_mode)
                    launched = True
                    # Serialize startup until Chrome connects or the connection budget ends.
                    status = bridge.status(max(0.0, deadline - time.monotonic()))
        except TimeoutError:
            status = bridge.status(0)
            if not status.get("connected"):
                return _launch_error("chrome_launch_in_progress",
                                     f"Another Chrome startup is in progress. Run {LAUNCH} after it finishes.", port)
        except FileNotFoundError:
            return _launch_error("chrome_not_found",
                                 f"Google Chrome executable was not found. Open Chrome manually, then run {SETUP}.", port)
        except OSError as exc:
            return _launch_error("chrome_launch_failed",
                                 f"Chrome could not start ({exc}). Open Chrome manually, then run {SETUP}.", port)
        if not status.get("connected") and not launched:
            status = bridge.status(max(0.0, deadline - time.monotonic()))
    health = companion_health(bridge, status)
    while (launched and window_mode != "hidden" and health.get("normal_windows") == 0
           and (remaining := deadline - time.monotonic()) > 0):
        time.sleep(min(0.25, remaining))
        health = companion_health(bridge, bridge.status(0))
    if launched and health["state"] == "chrome_not_running":
        health = {"state": "chrome_exited", "message": (
            'Chrome exited before the companion connected. Run {"action":"launch_chrome","window_mode":"normal"}.'
            if window_mode == "hidden" else f"Chrome exited before connecting. Open Chrome manually, then run {SETUP}."
        )}
    success = health["state"] == "ready"
    return {**health, "success": success, "launched": launched,
            "window_mode": window_mode if launched else None, "port": port,
            **({"error": health["message"]} if not success else {})}
