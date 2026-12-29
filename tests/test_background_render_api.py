from types import SimpleNamespace
from unittest.mock import Mock
import asyncio
import threading

from web_search_neo import bridge_claims, extra_actions, frame_health, main
from web_search_neo.mcp_compat import registered_tool


def _driver():
    driver = Mock()
    driver.is_extension_bridge = True
    driver.tab_id = 17
    driver.execute_script.side_effect = [True, {"fps": 0.0, "frames": 0, "elapsed_ms": 600},
                                         {"visibility": "hidden", "focused": False},
                                         True, {"fps": 60.0, "frames": 36, "elapsed_ms": 600},
                                         {"visibility": "hidden", "focused": False}]
    return driver


def test_lease_start_measures_actual_callbacks_and_never_activates(monkeypatch):
    driver = _driver()
    driver.bridge.request.return_value = {"active": True, "expires_at": 1234567}
    monkeypatch.setattr(frame_health.time, "sleep", lambda seconds: None)
    result = frame_health.render_lease(driver, "start")
    driver.bridge.request.assert_called_once_with("renderLease.start", {"tabId": 17}, timeout=10.0)
    assert result["success"] is True
    assert result["before"]["raf_fps"] == 0.0
    assert result["after"]["raf_fps"] == 60.0
    assert result["after"]["visibility"] == "hidden"
    assert result["rendering_verified"] is True
    assert result["still_throttled"] is False
    assert frame_health.assess(60.0, {"visibility": "hidden"})["throttled"] is False
    assert not driver.execute_cdp_cmd.called
    assert "requestAnimationFrame" in frame_health.LEASE_SAMPLE_START
    assert "setTimeout" not in frame_health.LEASE_SAMPLE_START


def test_lease_acknowledgement_is_distinct_from_rendering(monkeypatch):
    driver = _driver()
    driver.bridge.request.return_value = {"active": True, "expires_at": 1234567}
    monkeypatch.setattr(frame_health.time, "sleep", lambda seconds: None)
    driver.execute_script.side_effect = [True, {"fps": 0.0}, {}, True, {"fps": 2.0}, {}]
    result = frame_health.render_lease(driver, "start")
    assert result["lease"]["active"] is True
    assert result["rendering_verified"] is False
    assert result["still_throttled"] is True


def test_stop_and_status_work_without_waiting_for_raf():
    driver = _driver()
    driver.bridge.request.return_value = {"active": False}
    for operation in ("stop", "status"):
        result = frame_health.render_lease(driver, operation)
        assert result["success"] is True
        assert result["lease"]["active"] is False
        driver.bridge.request.assert_called_with(f"renderLease.{operation}", {"tabId": 17}, timeout=10.0)
    assert not driver.execute_script.called


def test_unsupported_companion_does_not_claim_success(monkeypatch):
    driver = _driver()
    driver.bridge.request.side_effect = RuntimeError("Unknown bridge method")
    monkeypatch.setattr(frame_health.time, "sleep", lambda seconds: None)
    result = frame_health.render_lease(driver, "start")
    assert result["success"] is False
    assert "Unknown bridge method" in result["error"]
    assert "lease" not in result
    driver.is_extension_bridge = False
    assert frame_health.render_lease(driver, "start")["success"] is False


def test_render_lease_methods_require_own_daemon_claim():
    client = SimpleNamespace(label="owner", pid=1, program="test")
    other = SimpleNamespace(label="other", pid=2, program="test")
    held = SimpleNamespace(client=other, held_seconds=lambda: 1)
    for operation in ("start", "stop", "status"):
        method = f"renderLease.{operation}"
        assert bridge_claims.check_tab_claim({}, [client], client, method, {"tabId": 17})[1]
        refusal = bridge_claims.check_tab_claim({17: held}, [client, other], client, method, {"tabId": 17})[1]
        assert "claimed by another agent" in refusal
        assert bridge_claims.check_tab_claim({17: held}, [other], other, method, {"tabId": 17}) == ("other", None)


def test_mcp_schema_exposes_lease_without_new_tool_and_legacy_default(monkeypatch):
    schema = main._capabilities("unthrottle")["input_schema"]["properties"]["operation"]
    assert schema["enum"] == ["legacy", "start", "stop", "status"]
    assert schema["default"] == "legacy"
    envelope = registered_tool(main.mcp, "web_action").parameters
    public_operation = envelope["properties"]["actions"]["items"]["properties"]["operation"]
    assert any(option.get("enum") == schema["enum"] for option in public_operation["anyOf"])
    driver = _driver()
    session = SimpleNamespace(driver=driver, render_mode="normal", lock=threading.RLock())
    monkeypatch.setattr(extra_actions, "_owned_session", lambda session_id: session)
    legacy = Mock(return_value={"success": True})
    monkeypatch.setattr(frame_health, "unthrottle", legacy)
    assert asyncio.run(extra_actions.browser_unthrottle("game"))["success"] is True
    legacy.assert_called_once_with(driver, "normal")
    driver.bridge.request.return_value = {"active": False}
    assert asyncio.run(extra_actions.browser_unthrottle("game", operation="stop"))["success"] is True
