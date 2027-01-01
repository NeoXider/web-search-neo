from __future__ import annotations

import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from web_search_neo import chrome_launch


@pytest.mark.parametrize(("ok", "member", "safe"), [
    (True, 0, True), (True, 1, False), (False, 0, False), (True, None, False),
])
def test_probe_requires_explicit_nonmembership_in_any_job(monkeypatch, ok, member, safe):
    def probe(handle, job, answer):
        assert handle == 42 and job is None
        if member is not None:
            ctypes.cast(answer, ctypes.POINTER(ctypes.c_int))[0] = member
        return ok

    kernel = SimpleNamespace(GetCurrentProcess=Mock(return_value=42), IsProcessInJob=Mock(side_effect=probe))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **kw: kernel, raising=False)
    assert chrome_launch._outside_jobs() is safe


def _access_denied():
    error = PermissionError("access denied")
    error.winerror = 5
    return error


def test_only_creation_access_denied_offers_daemon_broker(monkeypatch, tmp_path):
    popen = Mock(side_effect=_access_denied())
    monkeypatch.setattr(subprocess, "Popen", popen)
    with pytest.raises(chrome_launch.ChromeBreakawayDenied, match="isolate"):
        chrome_launch.launch_windows(str(tmp_path / "chrome.exe"), "normal")
    popen.assert_called_once()
    assert popen.call_args.kwargs["creationflags"] == 0x09000000


@pytest.mark.parametrize("error", [_access_denied(), subprocess.TimeoutExpired("helper", 10)])
def test_helper_wait_failure_never_offers_broker_or_retries(monkeypatch, tmp_path, error):
    process = Mock()
    process.wait.side_effect = [error, 1] if isinstance(error, subprocess.TimeoutExpired) else error
    popen = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", popen)
    with pytest.raises(OSError, match="isolate") as caught:
        chrome_launch.launch_windows(str(tmp_path / "chrome.exe"), "normal")
    assert not isinstance(caught.value, chrome_launch.ChromeBreakawayDenied)
    popen.assert_called_once()
    assert popen.call_args.kwargs["creationflags"] == 0x09000000
    if isinstance(error, subprocess.TimeoutExpired):
        process.kill.assert_called_once()


@pytest.mark.parametrize("status", [0, 20, 21, 100])
def test_launcher_waits_for_isolated_base_python_without_inheriting_stdio(monkeypatch, tmp_path, status):
    base = str(tmp_path / "base interpreter" / "python.exe")
    executable = str(tmp_path / "Google Chrome" / "chrome.exe")
    monkeypatch.setattr(sys, "_base_executable", base, raising=False)
    monkeypatch.setenv("__PYVENV_LAUNCHER__", "venv-redirector.exe")
    process = Mock()
    process.wait.return_value = status
    run = Mock(return_value=process)
    monkeypatch.setattr(subprocess, "Popen", run)
    if status:
        with pytest.raises(OSError):
            chrome_launch.launch_windows(executable, "hidden")
    else:
        chrome_launch.launch_windows(executable, "hidden")
    run.assert_called_once()
    assert run.call_args.args[0] == [base, "-I", "-S", str(Path(chrome_launch.__file__).resolve()), executable, "hidden"]
    options = run.call_args.kwargs
    assert options["creationflags"] == 0x09000000 and options["close_fds"]
    process.wait.assert_called_once_with(timeout=10)
    assert "__PYVENV_LAUNCHER__" not in options["env"]
    assert all(options[key] == subprocess.DEVNULL for key in ("stdin", "stdout", "stderr"))


@pytest.mark.parametrize("probe", [Mock(return_value=False), Mock(side_effect=OSError("probe denied"))])
def test_helper_never_starts_browser_under_nested_or_unknown_job(monkeypatch, tmp_path, probe):
    monkeypatch.setattr(chrome_launch.sys, "platform", "win32")
    monkeypatch.setattr(chrome_launch, "_outside_jobs", probe)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("launched Chrome"))
    assert chrome_launch._helper(str(tmp_path / "chrome.exe"), "normal") == chrome_launch._JOB_UNSAFE


@pytest.mark.parametrize("mode", ["normal", "minimized", "hidden"])
def test_helper_preserves_profile_window_modes_and_closes_stdio(monkeypatch, tmp_path, mode):
    executable = str(tmp_path / "Google Chrome" / "chrome.exe")
    monkeypatch.setattr(chrome_launch.sys, "platform", "win32")
    monkeypatch.setattr(chrome_launch, "_outside_jobs", lambda: True)
    monkeypatch.setattr(subprocess, "STARTUPINFO", lambda: SimpleNamespace(dwFlags=0), raising=False)
    monkeypatch.setattr(subprocess, "STARTF_USESHOWWINDOW", 1, raising=False)
    monkeypatch.setattr(subprocess, "DETACHED_PROCESS", 8, raising=False)
    popen = Mock()
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert chrome_launch._helper(executable, mode) == 0
    popen.assert_called_once()
    command = [executable] + (["--no-startup-window"] if mode == "hidden" else [])
    assert popen.call_args.args[0] == command
    options = popen.call_args.kwargs
    assert options["close_fds"] and options["creationflags"] == subprocess.DETACHED_PROCESS
    assert all(options[key] == subprocess.DEVNULL for key in ("stdin", "stdout", "stderr"))
    startup = options["startupinfo"]
    if mode == "minimized":
        assert startup.wShowWindow == 7 and startup.dwFlags & subprocess.STARTF_USESHOWWINDOW
    else:
        assert startup.dwFlags == 0


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows job membership and process flags")
def test_real_helper_only_launches_a_harmless_standin(tmp_path):
    # The system where.exe simply prints usage and exits. No real browser is involved.
    target = tmp_path / "chrome.exe"
    shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "where.exe", target)
    try:
        chrome_launch.launch_windows(str(target), "normal")
    except OSError as exc:
        # Some CI runners place the test suite inside a non-breakaway job.
        if getattr(exc.__cause__, "winerror", None) == 5 or "outside all Windows jobs" in str(exc):
            pytest.skip("This Windows job forbids an independent process")
        raise
