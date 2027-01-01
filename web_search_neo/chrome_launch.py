"""One-shot Windows launcher for Chrome's default profile.

This file also runs as a standalone, isolated Python script. Keep it stdlib-only.
The server waits for the helper to exit so it has no live child linking its
process tree to the user's browser when it reports a successful launch.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys

_BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
_JOB_UNSAFE = 20
_START_FAILED = 21
_NULL_IO = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)


class ChromeBreakawayDenied(OSError):
    """Windows refused the isolated helper before any browser could start."""


def _outside_jobs() -> bool:
    """A null job handle asks about *any* job, including enclosing jobs."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.IsProcessInJob.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
    kernel.IsProcessInJob.restype = ctypes.c_int
    inside = ctypes.c_int(-1)
    ok = kernel.IsProcessInJob(kernel.GetCurrentProcess(), None, ctypes.byref(inside))
    return bool(ok) and inside.value == 0


def _helper(executable: str, mode: str) -> int:
    path = Path(executable)
    if (sys.platform != "win32" or not path.is_absolute() or path.name.lower() != "chrome.exe"
            or mode not in {"normal", "hidden", "minimized"}):
        return _START_FAILED
    try:
        if not _outside_jobs():
            return _JOB_UNSAFE
    except (AttributeError, OSError, ctypes.ArgumentError):
        return _JOB_UNSAFE

    argv = [executable]
    startup = subprocess.STARTUPINFO()
    if mode == "minimized":
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 7  # SW_SHOWMINNOACTIVE
    elif mode == "hidden":
        argv.append("--no-startup-window")
    try:
        subprocess.Popen(argv, startupinfo=startup, creationflags=subprocess.DETACHED_PROCESS, **_NULL_IO)
    except OSError:
        return _START_FAILED
    return 0


def launch_windows(executable: str, mode: str) -> None:
    """Fail closed if the host prevents an independent default-profile launch."""
    # A venv redirector can spawn a second Python without our creation flags.
    # Run the actual interpreter directly, with no site hooks or package imports.
    python = getattr(sys, "_base_executable", None) or sys.executable
    env = os.environ.copy()
    env.pop("__PYVENV_LAUNCHER__", None)
    command = [python, "-I", "-S", str(Path(__file__).resolve()), str(Path(executable).absolute()), mode]
    try:
        process = subprocess.Popen(command, env=env, creationflags=_NO_WINDOW | _BREAKAWAY, **_NULL_IO)
    except OSError as exc:
        # Only a refusal at process creation can be brokered. An error while
        # waiting could follow a browser launch and must never retry startup.
        error = ChromeBreakawayDenied if getattr(exc, "winerror", None) == 5 else OSError
        raise error(f"Could not isolate Chrome startup from the MCP host ({exc})") from exc
    try:
        returncode = process.wait(timeout=10)
    except subprocess.TimeoutExpired as exc:
        try:
            process.kill()
            process.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        raise OSError(f"Could not isolate Chrome startup from the MCP host ({exc})") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise OSError(f"Could not isolate Chrome startup from the MCP host ({exc})") from exc
    _check_exit(returncode)


def launch_windows_from_daemon(executable: str, mode: str) -> None:
    """Reuse the helper's job membership and process checks in the independent daemon."""
    _check_exit(_helper(executable, mode))


def _check_exit(returncode: int) -> None:
    if returncode == _JOB_UNSAFE:
        raise OSError("Could not verify that Chrome startup is outside all Windows jobs")
    if returncode:
        raise OSError(f"Independent Chrome launcher failed with exit code {returncode}")


if __name__ == "__main__":
    sys.exit(_helper(*sys.argv[1:]) if len(sys.argv) == 3 else _START_FAILED)
