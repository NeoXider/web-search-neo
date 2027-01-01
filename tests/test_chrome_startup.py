from __future__ import annotations

import asyncio
import base64
import json
import logging
import subprocess
import sys
from types import SimpleNamespace

from mcp.shared.memory import create_connected_server_and_client_session
from mcp.types import CallToolResult
import pytest

from web_search_neo import bridge_attach, browser_tools, chrome_availability, chrome_bootstrap, chrome_bridge, main
from web_search_neo.contract.budget import CONTRACT_BUDGET


class FakeCompanion:
    connected = False
    stalled = False
    windows = 1

    def start(self):
        pass

    def status(self, wait_seconds):
        return {
            "connected": self.connected, "port": 8765,
            "browser": {"extension_version": chrome_bootstrap.expected_extension_version()},
        }

    def request(self, method, params=None, timeout=20):
        assert method == "runtime.health"
        if self.stalled:
            raise TimeoutError("probe timed out")
        return {"normal_windows": self.windows}


def test_eager_contract_keeps_session_preview_within_budget(monkeypatch):
    occupancy = main.persist_actions.sessions_overview()
    rows = [{"session_id": "first"}, *[{"session_id": f"parked-{i}", "last_title": "a" * 1000}
                                     for i in range(20)]]
    monkeypatch.setattr(main.persist_actions, "sessions_overview",
                        lambda: {**occupancy, "session_directory": rows})
    contract = main._capabilities()
    assert len(json.dumps(contract)) < CONTRACT_BUDGET - 100
    discovery = contract["discovery"]
    assert discovery["session_directory"] == "browser_status"
    assert discovery["sessions"] == rows[:1]
    assert discovery["sessions_omitted"] == len(rows) - 1


@pytest.fixture
def companion(monkeypatch, tmp_path):
    bridge = FakeCompanion()
    monkeypatch.setattr(chrome_availability, "token_path", lambda: tmp_path / "bridge-token")
    monkeypatch.setattr(chrome_bootstrap, "prepare_bridge_token", lambda: {"token_ready": True})
    for module in (browser_tools, chrome_bootstrap, chrome_bridge):
        monkeypatch.setattr(module, "get_chrome_bridge", lambda: bridge)
    return bridge


@pytest.mark.parametrize(("running", "connected", "expected", "hint"), [
    (False, False, "chrome_not_running", "launch_chrome"),
    (True, False, "companion_disconnected", "8765"),
    (True, True, "companion_unresponsive", "chrome://extensions"),
    (None, False, "chrome_process_unknown", "unknown"),
])
def test_status_and_setup_diagnose_chrome(monkeypatch, companion, running, connected, expected, hint):
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: running)
    companion.connected = connected
    companion.stalled = connected

    status = asyncio.run(main.web_info("status"))["current_chrome"]
    setup = asyncio.run(main.web_action([{"action": "setup_current_chrome"}]))["results"][0]["data"]
    assert status["health"]["state"] == setup["state"] == expected
    assert hint in status["next"] and hint in setup["next"]
    assert setup["ready"] is False


@pytest.mark.parametrize(("running", "hint"), [(False, "launch_chrome"), (True, "setup_current_chrome")])
def test_unavailable_error_names_the_right_next_action(monkeypatch, running, hint):
    bridge = chrome_bridge.ChromeBridge()
    monkeypatch.setattr(bridge, "wait_connected", lambda timeout: False)
    monkeypatch.setattr(chrome_bridge, "chrome_running", lambda: running)
    with pytest.raises(chrome_bridge.ChromeBridgeUnavailable, match=hint):
        bridge.request("tabs.create")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process snapshot")
def test_process_detection_matches_only_chrome_executable(monkeypatch):
    table = {7: (0, "chromedriver.exe"), 8: (0, "chrome_crashpad_handler.exe")}
    monkeypatch.setattr(chrome_availability, "windows_table", lambda: table)
    assert chrome_availability.chrome_running() is False
    table[9] = (0, "Chrome.exe")
    assert chrome_availability.chrome_running() is True


def test_launch_chrome_action_launches_once_and_checks_readiness(monkeypatch, companion):
    started = []
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: bool(started))
    monkeypatch.setattr(chrome_availability, "chrome_executable", lambda: "test-chrome")

    def spawn(executable, mode):
        started.append((executable, mode))
        companion.connected = True
        companion.windows = 0

    monkeypatch.setattr(chrome_availability, "_spawn", spawn)
    action = {"action": "launch_chrome", "window_mode": "hidden", "wait_seconds": 2}
    first, second = asyncio.run(main.web_action([action, action]))["results"]
    assert first["data"]["launched"] and first["data"]["window_mode"] == "hidden"
    assert first["data"]["normal_windows"] == 0
    assert second["data"]["launched"] is False
    assert started == [("test-chrome", "hidden")]


def test_hidden_start_ignores_isolated_headless_games(monkeypatch, companion):
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: True)
    monkeypatch.setattr(chrome_availability, "_only_headless_windows", lambda: True)
    monkeypatch.setattr(chrome_availability, "_start_default_profile", lambda mode: setattr(companion, "connected", True))
    result = chrome_availability.ensure_browser(companion, "hidden", 2)
    assert result["launched"] and result["success"]


def test_launch_waits_for_an_existing_chrome_without_spawning(monkeypatch, companion):
    waited = []
    original = companion.status

    def status(seconds):
        waited.append(seconds)
        return original(seconds)

    monkeypatch.setattr(companion, "status", status)
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: True)
    monkeypatch.setattr(chrome_availability, "_spawn", lambda *args: pytest.fail("spawned existing Chrome"))
    result = chrome_availability.ensure_browser(companion, "normal", 2)
    assert result["state"] == "companion_disconnected"
    assert result["success"] is result["launched"] is False
    assert waited[:2] == [0, 0] and 0 < waited[-1] <= 2


def test_normal_launch_waits_for_window_after_companion_connects(monkeypatch, companion):
    probes = []
    original = companion.request
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: False)
    monkeypatch.setattr(chrome_availability, "chrome_executable", lambda: "test-chrome")
    monkeypatch.setattr(chrome_availability, "_spawn", lambda *args: setattr(companion, "connected", True))

    def request(method, timeout):
        companion.windows = len(probes)
        probes.append(method)
        return original(method, timeout=timeout)

    monkeypatch.setattr(companion, "request", request)
    launch = chrome_availability.ensure_browser(companion, "normal", 2)
    assert probes == ["runtime.health", "runtime.health"]
    assert launch["launched"] and launch["normal_windows"] == 1


def test_legacy_companion_health_falls_back_to_read_only_tab_list(monkeypatch, companion):
    commands = []

    def request(method, timeout):
        commands.append(method)
        if method == "runtime.health":
            raise RuntimeError("Unknown bridge method: runtime.health")
        return []

    companion.connected = True
    monkeypatch.setattr(companion, "request", request)
    assert chrome_availability.companion_health(companion, companion.status(0))["state"] == "ready"
    assert commands == ["runtime.health", "tabs.list"]


@pytest.mark.parametrize(("mode", "flags"), [("normal", []), ("hidden", ["--no-startup-window"])])
def test_spawn_uses_chrome_default_profile(monkeypatch, mode, flags):
    calls = []
    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(chrome_availability, "popen_detached", lambda argv, **kwargs: calls.append((argv, kwargs)))
    chrome_availability._spawn("test-chrome", mode)
    assert calls[0][0] == ["test-chrome", *flags]
    assert calls[0][1]["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("mode", ["normal", "minimized", "hidden"])
def test_windows_profile_launch_never_falls_back_to_direct_spawn(monkeypatch, companion, mode):
    calls = []

    def denied(executable, requested_mode):
        calls.append((executable, requested_mode))
        raise OSError("Cannot isolate Chrome startup")

    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: False)
    monkeypatch.setattr(chrome_availability, "chrome_executable", lambda: "test-chrome")
    monkeypatch.setattr(chrome_availability, "launch_windows", denied)
    monkeypatch.setattr(chrome_availability, "popen_detached", lambda *a, **kw: pytest.fail("unsafe fallback"))
    result = chrome_availability.ensure_browser(companion, mode, 2)
    assert calls == [("test-chrome", mode)]
    assert not result["launched"] and not result["success"]
    assert result["state"] == "chrome_launch_failed"
    assert "Open Chrome manually" in result["error"] and "setup_current_chrome" in result["error"]


def _linked_companion(monkeypatch, companion):
    original = companion.status
    monkeypatch.setattr(companion, "status", lambda seconds: {**original(seconds), "daemon": {"linked": True}})


def test_breakaway_denial_hands_off_the_shared_lock_before_broker_launch(monkeypatch, companion):
    from contextlib import contextmanager
    from web_search_neo.chrome_launch import ChromeBreakawayDenied
    from pathlib import Path

    _linked_companion(monkeypatch, companion)
    held = False
    locks = []
    launched = []
    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: bool(launched))
    monkeypatch.setattr(chrome_availability, "chrome_executable", lambda **kwargs: "installed-chrome" if kwargs else "host-chrome")

    @contextmanager
    def exclusive(path, timeout):
        nonlocal held
        assert not held, "a daemon must acquire the lock only after the host releases it"
        held = True
        locks.append(Path(path))
        try:
            yield
        finally:
            held = False

    def denied(executable, mode):
        assert held and executable == "host-chrome"
        raise ChromeBreakawayDenied("access denied before helper started")

    def launch(executable, mode):
        assert held and executable == "installed-chrome"
        launched.append((executable, mode))
        companion.connected = True
        companion.windows = 0

    def broker(mode, seconds):
        assert not held
        return chrome_availability.broker_default_profile(mode, seconds, lambda: companion.connected)

    monkeypatch.setattr(chrome_availability, "exclusive", exclusive)
    monkeypatch.setattr(chrome_availability, "launch_windows", denied)
    monkeypatch.setattr(chrome_availability, "launch_windows_from_daemon", launch)
    monkeypatch.setattr(companion, "launch_default_profile", broker, raising=False)
    result = chrome_availability.ensure_browser(companion, "hidden", 2)
    assert result["success"] and result["launched"] and result["normal_windows"] == 0
    assert locks == [locks[0], locks[0]] and launched == [("installed-chrome", "hidden")]


def test_broker_rechecks_companion_after_host_lock_is_released(monkeypatch, companion):
    from web_search_neo.chrome_launch import ChromeBreakawayDenied

    _linked_companion(monkeypatch, companion)
    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: False)
    monkeypatch.setattr(chrome_availability, "chrome_executable", lambda: "host-chrome")
    def denied(*args):
        raise ChromeBreakawayDenied("access denied")
    def broker(mode, seconds):
        companion.connected = True  # another agent's launch completed during the handoff
        return chrome_availability.broker_default_profile(mode, seconds, lambda: companion.connected)
    monkeypatch.setattr(chrome_availability, "launch_windows", denied)
    monkeypatch.setattr(chrome_availability, "launch_windows_from_daemon", lambda *a: pytest.fail("duplicate launch"))
    monkeypatch.setattr(companion, "launch_default_profile", broker, raising=False)
    result = chrome_availability.ensure_browser(companion, "hidden", 2)
    assert result["success"] and not result["launched"]


def test_old_daemon_fails_closed_after_breakaway_denial(monkeypatch, companion):
    from web_search_neo.chrome_launch import ChromeBreakawayDenied

    _linked_companion(monkeypatch, companion)
    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: False)
    monkeypatch.setattr(chrome_availability, "chrome_executable", lambda: "host-chrome")
    def denied(*args):
        raise ChromeBreakawayDenied("access denied")
    def broker(*args):
        raise RuntimeError("Unknown bridge control method 'launch_default_profile'")
    monkeypatch.setattr(chrome_availability, "launch_windows", denied)
    monkeypatch.setattr(chrome_availability, "launch_windows_from_daemon", lambda *a: pytest.fail("unsafe fallback"))
    monkeypatch.setattr(companion, "launch_default_profile", broker, raising=False)
    result = chrome_availability.ensure_browser(companion, "normal", 2)
    assert result["state"] == "chrome_launch_failed" and not result["launched"]
    assert "Open Chrome manually" in result["message"] and "setup_current_chrome" in result["message"]


def test_broker_hidden_exit_offers_visible_choice_without_launching_it(monkeypatch, companion):
    from web_search_neo.chrome_launch import ChromeBreakawayDenied

    _linked_companion(monkeypatch, companion)
    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: False)
    monkeypatch.setattr(chrome_availability, "chrome_executable", lambda: "host-chrome")
    modes = []
    def denied(*args):
        raise ChromeBreakawayDenied("access denied")
    def broker(mode, seconds):
        modes.append(mode)
        return True  # launched, but Chrome exited before connecting
    monkeypatch.setattr(chrome_availability, "launch_windows", denied)
    monkeypatch.setattr(companion, "launch_default_profile", broker, raising=False)
    result = chrome_availability.ensure_browser(companion, "hidden", 2)
    assert result["state"] == "chrome_exited" and result["launched"] and not result["success"]
    assert modes == ["hidden"] and any(choice.get("window_mode") == "normal" for choice in result["choices"])


def test_daemon_broker_refuses_nested_job_and_current_profile_forbid(monkeypatch, companion, tmp_path):
    from web_search_neo import chrome_launch

    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chrome_launch, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: False)
    monkeypatch.setattr(chrome_availability, "chrome_executable", lambda **kw: str(tmp_path / "chrome.exe"))
    monkeypatch.setattr(chrome_launch, "_outside_jobs", lambda: False)
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("launched from a Windows job"))
    with pytest.raises(OSError, match="outside all Windows jobs"):
        chrome_availability.broker_default_profile("hidden", 1, lambda: False)
    monkeypatch.setenv("WSN_FORBID_CURRENT_PROFILE", "1")
    with pytest.raises(ValueError, match="WSN_FORBID_CURRENT_PROFILE"):
        chrome_availability.broker_default_profile("normal", 1, lambda: False)


def test_daemon_broker_never_launches_after_resolution_budget_expires(monkeypatch, companion, tmp_path):
    from contextlib import nullcontext

    now = [0.0]
    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chrome_availability, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(chrome_availability, "exclusive", lambda *a, **kw: nullcontext())
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: False)
    def resolve(**kwargs):
        now[0] += 2
        return str(tmp_path / "chrome.exe")
    monkeypatch.setattr(chrome_availability, "chrome_executable", resolve)
    monkeypatch.setattr(chrome_availability, "launch_windows_from_daemon", lambda *a: pytest.fail("expired launch"))
    with pytest.raises(TimeoutError, match="budget expired"):
        chrome_availability.broker_default_profile("hidden", 1, lambda: False)


def test_daemon_broker_rechecks_connection_during_path_resolution(monkeypatch, companion, tmp_path):
    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: False)
    def resolve(**kwargs):
        companion.connected = True
        return str(tmp_path / "chrome.exe")
    monkeypatch.setattr(chrome_availability, "chrome_executable", resolve)
    monkeypatch.setattr(chrome_availability, "launch_windows_from_daemon", lambda *a: pytest.fail("duplicate launch"))
    assert chrome_availability.broker_default_profile("hidden", 1, lambda: companion.connected) is False


def test_concurrent_broker_launches_are_serialized_and_rechecked(monkeypatch, companion, tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import threading

    monkeypatch.setattr(chrome_availability, "sys", SimpleNamespace(platform="win32"))
    connected = threading.Event()
    started = threading.Event()
    second = threading.Event()
    calls = []
    monkeypatch.setattr(chrome_availability, "chrome_running", lambda: bool(calls))
    monkeypatch.setattr(chrome_availability, "chrome_executable", lambda **kw: str(tmp_path / "chrome.exe"))
    def launch(executable, mode):
        calls.append(mode)
        started.set()
        assert second.wait(1)
        connected.set()
    monkeypatch.setattr(chrome_availability, "launch_windows_from_daemon", launch)
    def competing():
        second.set()
        return chrome_availability.broker_default_profile("hidden", 2, connected.is_set)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(chrome_availability.broker_default_profile, "hidden", 2, connected.is_set)
        assert started.wait(1)
        other = pool.submit(competing)
        assert first.result(timeout=3) is True and other.result(timeout=3) is False
    assert calls == ["hidden"]


def test_launch_respects_current_profile_guard(monkeypatch, companion):
    monkeypatch.setenv("WSN_FORBID_CURRENT_PROFILE", "1")
    with pytest.raises(ValueError, match="WSN_FORBID_CURRENT_PROFILE"):
        chrome_availability.ensure_browser(companion, "normal", 2)


def test_open_only_launches_chrome_on_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(browser_tools._companion_refresh, "refresh_stale_companion", lambda **kwargs: None)
    launched = []
    monkeypatch.setattr(browser_tools, "get_chrome_bridge", lambda: object())

    def launch(bridge, mode, wait):
        launched.append((mode, wait))
        return {"success": False, "message": "fake launch failed"}

    def no_connection(*args, **kwargs):
        raise chrome_bridge.ChromeBridgeUnavailable("Chrome is closed")

    monkeypatch.setattr(browser_tools, "ensure_browser", launch)
    monkeypatch.setattr(browser_tools, "_create_session", no_connection)
    action = {"action": "open", "url": "https://example.test", "profile_mode": "current"}
    outcome = asyncio.run(main.web_action([action]))
    assert not outcome["success"] and "Chrome is closed" in json.dumps(outcome)
    assert launched == []
    outcome = asyncio.run(main.web_action([{**action, "auto_launch": True}]))
    assert not outcome["success"] and "fake launch failed" in json.dumps(outcome)
    outcome = asyncio.run(main.web_action([{**action, "auto_launch": True, "window_mode": "minimized"}]))
    assert not outcome["success"] and "fake launch failed" in json.dumps(outcome)
    assert launched == [("hidden", 30), ("minimized", 30)]


def test_attach_override_reaches_worker_and_does_not_leak(monkeypatch):
    monkeypatch.setenv("WSN_ATTACH_TIMEOUT", "90")
    monkeypatch.setattr(main.persist_actions, "open_page", lambda *args, **kwargs: {
        "attach_limit": bridge_attach.attach_timeout(),
    })
    action = {"action": "open", "url": "https://example.test", "profile_mode": "current"}
    result = asyncio.run(main.web_action([{**action, "attach_timeout_seconds": 240}, action]))
    assert [row["data"]["attach_limit"] for row in result["results"]] == [240, 90]


@pytest.mark.parametrize(("responsive", "override"), [(True, None), (False, None), (True, 45)])
def test_attach_wait_extends_only_when_chrome_answers(monkeypatch, caplog, responsive, override):
    monkeypatch.delenv("WSN_ATTACH_TIMEOUT", raising=False)
    now = [0.0]
    probes = []
    monkeypatch.setattr(bridge_attach, "time", type("Clock", (), {"monotonic": lambda: now[0]}))

    class Answer:
        def wait(self, seconds):
            now[0] = min(now[0] + seconds, 72)
            return self.is_set()

        def is_set(self):
            return now[0] >= 72

    def probe(seconds):
        probes.append(seconds)
        if not responsive:
            raise TimeoutError

    with bridge_attach.attach_limit(override), caplog.at_level(logging.INFO):
        wait = bridge_attach.AttachWait(bridge_attach.attach_timeout())
        if override is not None:
            with pytest.raises(TimeoutError, match="45 s"):
                wait.wait(Answer(), 17, probe)
            assert now[0] == 45 and probes == []
        elif not responsive:
            with pytest.raises(TimeoutError, match="read-only probe after 60 s"):
                wait.wait(Answer(), 17, probe)
            assert probes == [5]
        else:
            wait.wait(Answer(), 17, probe)
            assert probes == [5] and now[0] == 72
            assert "Chrome is responding" in caplog.text


def test_attach_progress_reaches_an_mcp_client_with_a_progress_token(monkeypatch):
    messages = []

    def open_page(*args, **kwargs):
        bridge_attach._report("Still attaching")
        return {"success": True}

    async def progress(done, total, message):
        messages.append(message)

    monkeypatch.setattr(main.persist_actions, "open_page", open_page)

    async def exercise():
        async with create_connected_server_and_client_session(main.mcp) as session:
            answer = await session.call_tool("web_action", {
                "actions": [{"action": "open", "url": "https://example.test", "profile_mode": "current"}],
            }, progress_callback=progress)
            assert not answer.isError

    asyncio.run(exercise())
    assert messages == ["Still attaching"]


def test_screenshot_is_valid_mcp_content_over_memory_transport(monkeypatch):
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a5xsAAAAASUVORK5CYII=")
    meta = {"width": 1, "height": 1, "frame_id": 7}
    monkeypatch.setattr(browser_tools, "capture_with_metadata", lambda *args: (png, meta))

    async def exercise():
        local = await main.web_info("screenshot", {"session_id": "visible"})
        assert isinstance(local, CallToolResult)
        assert json.loads(local.model_dump_json())["content"][0]["type"] == "image"
        async with create_connected_server_and_client_session(main.mcp) as session:
            result = await session.call_tool("web_info", {"topic": "screenshot", "params": {"session_id": "visible"}})
        assert not result.isError and result.structuredContent is None
        image, text = result.content
        assert image.type == "image" and image.mimeType == "image/png"
        assert base64.b64decode(image.data) == png
        assert text.type == "text" and json.loads(text.text) == meta

    asyncio.run(exercise())
