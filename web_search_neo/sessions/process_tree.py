"""Which processes a process started - read so that a reused pid never adopts a stranger.

Windows records a parent pid for every process but never clears it: when the
parent exits, its pid can be handed to a new program, and every process the old
parent left behind now looks like a child of that newcomer. A chromedriver
started a minute ago can therefore "have" a chrome.exe that the owner started
this morning. A real child is always younger than its parent, so a listed child
that started before its parent is not one, and it is dropped here - before
anybody records it as the browser to retire, or kills it as part of a tree.
POSIX reparents orphans to init, but the same age test costs nothing there.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MAX_FAMILY = 512


class _FileTime(ctypes.Structure):
    _fields_ = [("low", ctypes.c_ulong), ("high", ctypes.c_ulong)]


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("usage", ctypes.c_ulong), ("pid", ctypes.c_ulong),
                ("heap", ctypes.c_size_t), ("module", ctypes.c_ulong), ("threads", ctypes.c_ulong),
                ("parent", ctypes.c_ulong), ("priority", ctypes.c_long), ("flags", ctypes.c_ulong),
                ("exe", ctypes.c_wchar * 260)]


def _windows_api() -> Any:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel.GetProcessTimes.argtypes = (ctypes.c_void_p,) + (ctypes.POINTER(_FileTime),) * 4
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
    kernel.WaitForSingleObject.restype = ctypes.c_ulong
    return kernel


def _handle_stamp(kernel: Any, handle: Any) -> str | None:
    times = [_FileTime() for _ in range(4)]
    if not kernel.GetProcessTimes(handle, *(ctypes.byref(item) for item in times)):
        return None
    return f"win:{(times[0].high << 32) | times[0].low}"


def _windows_started_at(pid: int) -> str | None:
    kernel = _windows_api()
    handle = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        return _handle_stamp(kernel, handle)
    finally:
        kernel.CloseHandle(handle)


def driver_stamp(process: Any) -> str | None:
    """Read the launcher's retained Popen handle, or the parked service's saved stamp."""
    handle = getattr(process, "_handle", None)
    if handle is not None:
        return _handle_stamp(_windows_api(), int(handle))
    return getattr(process, "stamp", None)


def terminate_verified(pid: int, expected: str) -> str | None:
    """Check and terminate on one handle. A numeric PID can be reused between calls."""
    kernel = _windows_api()
    # PROCESS_TERMINATE | SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel.OpenProcess(0x0001 | 0x00100000 | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # ERROR_INVALID_PARAMETER means the process has already gone.
        return None if ctypes.get_last_error() == 87 else f"cannot open PID {pid} for verified cleanup"
    try:
        if not expected or _handle_stamp(kernel, handle) != expected:
            return f"PID {pid} changed or could not be verified"
        state = kernel.WaitForSingleObject(handle, 0)
        if state == 0:
            return None
        if state != 258:  # WAIT_TIMEOUT means this process is still alive.
            return f"cannot verify the state of PID {pid}"
        if not kernel.TerminateProcess(handle, 1) and kernel.WaitForSingleObject(handle, 0) != 0:
            return f"cannot terminate PID {pid}"
        if kernel.WaitForSingleObject(handle, 1000) != 0:
            return f"exit of PID {pid} could not be verified"
        return None
    finally:
        kernel.CloseHandle(handle)


def started_at(pid: Any) -> str | None:
    """An opaque stamp of when ``pid`` started, or ``None`` when it cannot be read.

    Two reads of the same process give the same stamp; a reused pid gives another.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        if sys.platform == "win32":
            return _windows_started_at(pid)
        stat = Path(f"/proc/{pid}/stat")
        if stat.exists():
            fields = stat.read_text(encoding="utf-8", errors="replace").rsplit(")", 1)[1].split()
            return f"proc:{fields[19]}"  # starttime, field 22 of stat
        done = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True,
                              text=True, timeout=5)
        stamp = done.stdout.strip()
        return f"ps:{stamp}" if done.returncode == 0 and stamp else None
    except (OSError, IndexError, ValueError, subprocess.SubprocessError):
        return None


def _windows_exited(pid: int) -> bool | None:
    """True when the process has exited (its object may live on while a handle is open); None if unknown."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel32.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return None
        return code.value != 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def still_running(pid: int, stamp: str | None) -> bool:
    """``pid`` still runs as the very process stamped ``stamp``.

    A start stamp stays readable after exit for as long as somebody holds a
    handle (subprocess.Popen does), so the exit code is asked as well.
    """
    if not stamp or started_at(pid) != stamp:
        return False
    if sys.platform == "win32":
        return _windows_exited(pid) is not True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _order(stamp: str | None) -> int | None:
    """A stamp as a comparable number (Windows FILETIME, /proc clock ticks); None for other kinds."""
    kind, _, value = str(stamp or "").partition(":")
    return int(value) if kind in {"win", "proc"} and value.isdigit() else None


def younger_or_unknown(child_stamp: str | None, parent_stamp: str | None) -> bool:
    """False only when both stamps are known and the "child" started before its "parent"."""
    child, parent = _order(child_stamp), _order(parent_stamp)
    return child is None or parent is None or child >= parent


def windows_table() -> dict[int, tuple[int, str]] | None:
    """Every process as pid -> (parent pid, executable), from one Toolhelp snapshot; None if unavailable."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (AttributeError, OSError):
        return None
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.CreateToolhelp32Snapshot.argtypes = (ctypes.c_ulong, ctypes.c_ulong)
    kernel32.Process32FirstW.argtypes = (ctypes.c_void_p, ctypes.POINTER(_ProcessEntry))
    kernel32.Process32NextW.argtypes = (ctypes.c_void_p, ctypes.POINTER(_ProcessEntry))
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return None
    table: dict[int, tuple[int, str]] = {}
    try:
        entry = _ProcessEntry()
        entry.size = ctypes.sizeof(_ProcessEntry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            table[int(entry.pid)] = (int(entry.parent), str(entry.exe))
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # Only ERROR_NO_MORE_FILES ends a complete snapshot.
            return None
    finally:
        kernel32.CloseHandle(snapshot)
    return table


def _listed_children(pid: int, table: dict[int, tuple[int, str]] | None) -> list[tuple[int, str]]:
    if table is not None:
        return [(child, exe) for child, (parent, exe) in table.items() if parent == pid and child != pid]
    listed = subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True, timeout=5)
    found = []
    for child in (int(item) for item in listed.stdout.split() if item.isdigit()):
        name = subprocess.run(["ps", "-o", "comm=", "-p", str(child)], capture_output=True,
                              text=True, timeout=5).stdout.strip()
        found.append((child, os.path.basename(name)))
    return found


def children(pid: Any, *, table: dict[int, tuple[int, str]] | None = None,
             stamp_of: Any = None) -> list[tuple[int, str]]:
    """Direct children of ``pid`` as ``(pid, executable)``, strangers behind a reused pid left out.

    ``table`` and ``stamp_of`` exist for tests (a prepared snapshot and stamps).
    """
    stamp_of = stamp_of or started_at
    try:
        pid = int(pid)
        if table is None and sys.platform == "win32":
            table = windows_table()
            if table is None:
                return []
        listed = _listed_children(pid, table)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    parent_stamp = stamp_of(pid)
    return [(child, exe) for child, exe in listed if younger_or_unknown(stamp_of(child), parent_stamp)]


def _snapshot_cutoff() -> int:
    # FILETIME ticks since 1601. A PID born after the snapshot began cannot
    # safely be associated with an edge in the table we are about to read.
    return time.time_ns() // 100 + 116444736000000000


def _windows_order(stamp: str | None) -> int | None:
    return _order(stamp) if isinstance(stamp, str) and stamp.startswith("win:") else None


def chrome_child(driver_pid: int, driver_stamp: str | None) -> tuple[int | None, str | None]:
    """Record the exact identity checked against the driver, without a second PID lookup."""
    parent = _windows_order(driver_stamp)
    if parent is None:
        return None, None
    cutoff = _snapshot_cutoff()
    table = windows_table()
    if not table or driver_pid not in table or started_at(driver_pid) != driver_stamp:
        return None, None
    for pid, name in _listed_children(driver_pid, table):
        if "chrome" in name.lower() and "driver" not in name.lower():
            stamp = started_at(pid)
            child = _windows_order(stamp)
            if child is not None and parent <= child <= cutoff:
                return pid, stamp
    return None, None


def family(pid: int, *, table: dict[int, tuple[int, str]] | None = None,
           stamp_of: Any = None) -> list[tuple[int, str | None]] | None:
    """Windows cleanup tree, parents first. An unknown stamp marks a skipped subtree.

    None means no snapshot, [] means a missing or unverifiable root. Both
    prohibit PID-based cleanup. Merely listing children for diagnostics follows
    the more permissive rules in children().
    """
    stamp_of = stamp_of or started_at
    cutoff = _snapshot_cutoff()
    if table is None:
        table = windows_table()
        if table is None:
            return None
    if pid not in table:
        return []
    root = stamp_of(pid)
    start = _windows_order(root)
    if start is None or start > cutoff:
        return []
    out = [(pid, root)]
    seen = {pid}
    for parent, parent_stamp in out:
        born = _windows_order(parent_stamp)
        if born is None:
            continue
        for child, _exe in _listed_children(parent, table):
            if child in seen:
                continue
            seen.add(child)
            if len(out) >= MAX_FAMILY:
                out.append((child, None))
                return out
            stamp = stamp_of(child)
            when = _windows_order(stamp)
            if when is not None and when < born:
                continue  # An older process belongs to a previous holder of the parent PID.
            out.append((child, stamp if when is not None and when <= cutoff else None))
    return out
