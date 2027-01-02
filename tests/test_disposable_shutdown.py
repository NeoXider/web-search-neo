"""Verify Windows ownership and handle lifetime without creating processes or jobs."""
import ctypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from web_search_neo import process_probe as probe


class Service:
    def __init__(self):
        self.calls = []

    def start(self):
        self.process = SimpleNamespace(_handle=181)
        self.calls.append("started")

    def stop(self):
        self.calls.append("stopped")


@pytest.mark.parametrize("mode,headless,profile", [
    ("current", False, None), ("attach", True, None), ("persistent", True, None),
    ("isolated", False, None), ("temporary", True, {}), ("isolated", True, {"durable_profile": True}),
])
def test_borrowed_visible_and_persistent_are_not_job_members(monkeypatch, mode, headless, profile):
    monkeypatch.setattr(probe.sys, "platform", "win32")
    assert probe.driver_service(Service, mode, headless, profile) is Service


def test_detached_and_non_windows_launches_keep_the_original_service(monkeypatch):
    monkeypatch.setattr(probe.sys, "platform", "win32")
    with probe.detached_launch():
        assert probe.driver_service(Service, "temporary", True, None) is Service
    monkeypatch.setattr(probe.sys, "platform", "linux")
    assert probe.driver_service(Service, "isolated", True, None) is Service


@pytest.mark.parametrize("mode", ["isolated", "temporary"])
@pytest.mark.parametrize("denied", [False, True])
def test_private_job_is_bound_by_handle_before_session_start(monkeypatch, mode, denied):
    monkeypatch.setattr(probe.sys, "platform", "win32")
    kernel = Mock()
    kernel.CreateJobObjectW.return_value = 47
    kernel.AssignProcessToJobObject.return_value = not denied
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: kernel, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda *a: OSError(), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    service = probe.driver_service(Service, mode, True, None)()
    service.start()
    kernel.CreateJobObjectW.assert_called_once_with(None, None)
    job, info, limits, size = kernel.SetInformationJobObject.call_args.args
    assert (job, info, size) == (47, 9, ctypes.sizeof(probe._ExtendedLimits))
    assert limits._obj.basic.flags == 0x2000
    kernel.AssignProcessToJobObject.assert_called_once_with(47, 181)
    assert kernel.CloseHandle.call_count == int(denied)
    service.stop()
    service.stop()
    kernel.CloseHandle.assert_called_once_with(47)
    assert service.calls == ["started", "stopped", "stopped"]
