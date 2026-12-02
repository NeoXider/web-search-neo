"""Offline mock-only tests. No real browser, messenger, or terminal sends."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import threading
from types import MappingProxyType, SimpleNamespace

import pytest

from web_search_neo import parent_chat_adapter as ui


NOW = datetime(2035, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
NOW_TEXT = "2035-01-01T12:00:00Z"
DUE = "2035-01-01T13:00:00Z"
TEXT = "Текст\r\nУрок 👩‍💻 👍🏽\nбез нормализации"


def intent(*, platform="fixture", mode="immediate"):
    return {
        "version": 1, "lesson_id": "lesson-1", "recipient_id": "recipient-1",
        "platform": platform, "account": "teacher@example", "peer": "peer-123",
        "text": TEXT, "mode": mode, "due_utc": DUE, "zone": "Asia/Yekaterinburg",
        "revision": "revision-1", "adapter_version": "fixture-v1",
    }


class FixtureDriver:
    """Interprets only the two fixed scripts and records fixed CDP gestures."""

    current_url = ui._FIXTURE_URL

    def __init__(self):
        self.calls = []
        self.data = {
            "origin": "https://parent-chat-fixture.invalid", "peer": "peer-123",
            "title": "Родители 💬", "account": "teacher@example", "composer": "",
            "replies": 0, "attachments": 0, "banners": 0, "modal": "",
            "due": "", "zone": "", "target": "Send", "target_ready": True,
            "point": {"x": 100, "y": 200}, "messages_complete": True,
            "messages": [{"id": "old-1", "text": "old", "peer": "peer-123",
                          "time": "2034-12-31T12:00:00Z", "state": "sent", "outgoing": True}],
        }
        self.on_release = lambda: None
        self.on_snapshot = lambda: None
        self.prepare_hook = lambda text: text
        self.fail_on = None
        self.is_authorized = lambda: False

    def execute_script(self, script, *args):
        if script == ui._SNAPSHOT_SCRIPT:
            assert not args
            self.calls.append("snapshot")
            self.on_snapshot()
            return deepcopy(self.data)
        assert script == ui._PREPARE_SCRIPT
        assert self.is_authorized(), "UI mutation happened before guard consume"
        self.calls.append("prepare")
        text, due, zone, peer, title, account = args
        assert (peer, title, account) == ("peer-123", "Родители 💬", "teacher@example")
        self.data["composer"] = self.prepare_hook(text)
        if due:
            self.data.update(modal="schedule", due=due, zone=zone, target="Schedule")
        return True

    def execute_cdp_cmd(self, command, params):
        assert command == "Input.dispatchMouseEvent"
        assert params["type"] in ("mousePressed", "mouseReleased")
        self.calls.append(params["type"])
        if self.fail_on == params["type"]:
            raise TimeoutError("unknown if Chrome received pointer input")
        if params["type"] == "mouseReleased":
            self.on_release()
        return {}


class FakeGuard:
    """The authorize closure stands in for an atomic durable guard.commit."""

    def __init__(self, claims):
        self.claims = deepcopy(claims)
        self.consumed = False
        self.commits = 0
        self.finishes = []
        self.fail_authorize = False
        self.fail_finish = False
        self.lock = threading.Lock()

    def authorize(self):
        with self.lock:
            self.commits += 1
            if self.fail_authorize or self.consumed:
                raise RuntimeError("no permit")
            self.consumed = True
            return SimpleNamespace(intent=MappingProxyType(deepcopy(self.claims)))

    def finish(self, permit, *, outcome, confirmed):
        self.finishes.append((outcome, confirmed))
        if self.fail_finish:
            raise RuntimeError("finish uncertain")


class Harness:
    def __init__(self, *, platform="fixture", mode="immediate", expires=NOW + timedelta(minutes=1)):
        self.claims = intent(platform=platform, mode=mode)
        self.expires = expires
        self.guard = FakeGuard(self.claims)
        self.driver = FixtureDriver()
        self.driver.is_authorized = lambda: self.guard.consumed
        self.binding = ui.Binding("run-1", 41, "window-1", "Родители 💬")
        self.identity_value = ui.BrowserIdentity("run-1", 41, "window-1", True, False)
        self.session_lock = threading.RLock()
        self.now = NOW
        self.adapter = self.create_adapter()

    def create_adapter(self):
        return ui.ParentChatAdapter(
            MappingProxyType(deepcopy(self.claims)), self.binding,
            driver=self.driver, identity=lambda: self.identity_value,
            authorize=self.guard.authorize, finish=self.guard.finish,
            authorization_expires_at=self.expires,
            session_lock=self.session_lock, clock=lambda: self.now,
        )

    def preview_prepare(self):
        assert self.adapter.preview().status == "preview"
        assert self.adapter.prepare().status == "prepared"

    def add_evidence(self, **changes):
        row = {"id": "new-2", "text": TEXT, "peer": "peer-123", "outgoing": True,
               "time": DUE if self.claims["mode"] == "scheduled" else NOW_TEXT,
               "state": "scheduled" if self.claims["mode"] == "scheduled" else "sent"}
        row.update(changes)
        self.driver.data["messages"].append(row)

    @property
    def terminal_attempts(self):
        return self.driver.calls.count("mousePressed")


def test_preview_is_read_only_and_displays_exact_intent():
    h = Harness()
    result = h.adapter.preview()
    assert result.status == "preview"
    assert result.preview.text == TEXT
    assert result.preview.peer == h.claims["peer"]
    assert result.preview.title == h.binding.title
    assert result.preview.browser_run == "run-1"
    assert result.preview.tab_id == 41
    assert h.driver.calls == ["snapshot"]
    assert not h.guard.consumed


@pytest.mark.parametrize("platform", ["max", "MAX", "telegram", "tg-web-k", "anything-else"])
@pytest.mark.parametrize("mode", ["immediate", "scheduled"])
def test_real_profiles_fail_closed_without_authorizing_or_touching_driver(platform, mode):
    h = Harness(platform=platform, mode=mode)
    assert h.adapter.preview().status == "blocked"
    assert h.adapter.prepare().status == "blocked"
    assert h.adapter.commit().status == "blocked"
    assert h.driver.calls == []
    assert h.guard.commits == 0


def test_unknown_profile_version_does_not_touch_browser():
    h = Harness()
    h.claims["adapter_version"] = "fixture-v2"
    adapter = h.create_adapter()
    assert adapter.preview().status == "blocked"
    assert h.driver.calls == []
    assert h.guard.commits == 0


def test_client_cannot_supply_script_selector_or_coordinates_in_intent():
    h = Harness()
    for key in ("javascript", "selector", "coordinates", "url"):
        altered = dict(h.claims, **{key: "untrusted"})
        with pytest.raises(ValueError, match="intent fields"):
            ui.ParentChatAdapter(
                altered, h.binding, driver=h.driver, identity=lambda: h.identity_value,
                authorize=h.guard.authorize, authorization_expires_at=NOW + timedelta(minutes=1),
                session_lock=h.session_lock,
            )
    assert h.driver.calls == []


@pytest.mark.parametrize("field,bad", [
    ("peer", "another chat"), ("title", "Родители 💬 "), ("account", "another account"),
    ("composer", "old draft"), ("replies", 1), ("attachments", 1), ("banners", 1),
    ("modal", "schedule"), ("due", DUE), ("zone", "UTC"),
    ("origin", "https://other.invalid"), ("messages_complete", False),
])
def test_preview_mismatch_prevents_all_mutations_and_clicks(field, bad):
    h = Harness()
    h.driver.data[field] = bad
    assert h.adapter.preview().status == "blocked"
    assert h.guard.commits == 0
    assert "prepare" not in h.driver.calls
    assert h.terminal_attempts == 0


@pytest.mark.parametrize("identity", [
    ui.BrowserIdentity("old-run", 41, "window-1", True, False),
    ui.BrowserIdentity("run-1", 42, "window-1", True, False),
    ui.BrowserIdentity("run-1", 41, "other-window", True, False),
    ui.BrowserIdentity("run-1", 41, "window-1", False, False),
    ui.BrowserIdentity("run-1", 41, "window-1", True, True),
    ui.BrowserIdentity("", 41, "window-1", True, False),
])
def test_wrong_run_tab_frame_or_child_window_fails_closed(identity):
    h = Harness()
    h.identity_value = identity
    assert h.adapter.preview().status == "blocked"
    assert h.driver.calls == []
    assert h.terminal_attempts == 0


def test_changed_identity_during_snapshot_is_not_trusted():
    h = Harness()
    h.driver.on_snapshot = lambda: setattr(h, "identity_value", ui.BrowserIdentity("run-2", 41, "window-1", True, False))
    assert h.adapter.preview().status == "blocked"
    assert h.guard.commits == 0


def test_url_comes_from_driver_not_only_the_snapshot():
    h = Harness()
    h.driver.current_url = "https://evil.invalid/"
    assert h.adapter.preview().status == "blocked"
    assert h.driver.calls == []


def test_guard_is_consumed_before_preparation_and_preview_is_not_a_send():
    h = Harness()
    h.preview_prepare()
    assert h.guard.commits == 1
    assert h.driver.calls.count("prepare") == 1
    assert h.terminal_attempts == 0
    assert h.driver.data["composer"] == TEXT


def test_changed_context_after_preview_is_rechecked_before_mutation():
    h = Harness()
    assert h.adapter.preview().status == "preview"
    h.driver.data["composer"] = "stale draft"
    assert h.adapter.prepare().status == "uncertain"
    assert h.guard.finishes == [("uncertain", False)]
    assert "prepare" not in h.driver.calls
    assert h.terminal_attempts == 0


def test_mutable_permit_intent_is_rejected():
    h = Harness()
    assert h.adapter.preview().status == "preview"
    h.adapter._authorize = lambda: SimpleNamespace(intent=deepcopy(h.claims))
    assert h.adapter.prepare().status == "uncertain"
    assert "prepare" not in h.driver.calls
    assert h.terminal_attempts == 0


def test_changed_permit_intent_never_mutates_ui():
    h = Harness()
    assert h.adapter.preview().status == "preview"
    h.guard.claims["peer"] = "different-peer"
    assert h.adapter.prepare().status == "uncertain"
    assert "prepare" not in h.driver.calls
    assert h.terminal_attempts == 0
    assert h.guard.finishes == [("uncertain", False)]


def test_failed_or_ambiguous_guard_consume_never_retried():
    h = Harness()
    assert h.adapter.preview().status == "preview"
    h.guard.fail_authorize = True
    assert h.adapter.prepare().status == "uncertain"
    assert h.adapter.prepare().status == "uncertain"
    assert h.guard.commits == 1
    assert "prepare" not in h.driver.calls
    assert h.terminal_attempts == 0


def test_normalized_crlf_is_not_exact_so_no_send():
    h = Harness()
    h.driver.prepare_hook = lambda text: text.replace("\r\n", "\n")
    assert h.adapter.preview().status == "preview"
    assert h.adapter.prepare().status == "uncertain"
    assert h.adapter.commit().status == "uncertain"
    assert h.terminal_attempts == 0


@pytest.mark.parametrize("field,bad", [
    ("composer", TEXT + " "), ("composer", TEXT.replace("\r\n", "\n")),
    ("peer", "wrong-peer"), ("title", "wrong title"), ("account", "other account"),
    ("replies", 1), ("attachments", 1), ("banners", 1), ("modal", "other"),
    ("target", "Other"), ("target_ready", False), ("point", {"x": float("nan"), "y": 1}),
    ("messages_complete", False),
])
def test_final_check_blocks_click_on_any_changed_context(field, bad):
    h = Harness()
    h.preview_prepare()
    h.driver.data[field] = bad
    assert h.adapter.commit().status == "blocked"
    assert h.adapter.commit().status == "blocked"
    assert h.terminal_attempts == 0
    assert h.guard.finishes == [("uncertain", False)]


@pytest.mark.parametrize("changed", [
    ui.BrowserIdentity("run-2", 41, "window-1", True, False),
    ui.BrowserIdentity("run-1", 42, "window-1", True, False),
    ui.BrowserIdentity("run-1", 41, "window-1", True, True),
])
def test_identity_rechecked_before_terminal_event(changed):
    h = Harness()
    h.preview_prepare()
    h.identity_value = changed
    assert h.adapter.commit().status == "blocked"
    assert h.terminal_attempts == 0


@pytest.mark.parametrize("field,bad", [("due", "2035-01-01T13:01:00Z"),
                                       ("zone", "UTC"), ("modal", ""),
                                       ("target", "Send")])
def test_schedule_requires_exact_due_zone_modal_and_button(field, bad):
    h = Harness(mode="scheduled")
    h.preview_prepare()
    h.driver.data[field] = bad
    assert h.adapter.commit().status == "blocked"
    assert h.terminal_attempts == 0


def test_expired_authorization_after_prepare_never_clicks():
    h = Harness()
    h.preview_prepare()
    h.now = NOW + timedelta(minutes=1)
    assert h.adapter.commit().status == "blocked"
    assert h.terminal_attempts == 0
    assert h.guard.finishes == [("uncertain", False)]


def test_authorization_expired_during_consume_does_not_mutate():
    h = Harness()
    assert h.adapter.preview().status == "preview"
    def authorize():
        permit = h.guard.authorize()
        h.now = NOW + timedelta(minutes=1)
        return permit
    h.adapter._authorize = authorize
    assert h.adapter.prepare().status == "uncertain"
    assert "prepare" not in h.driver.calls
    assert h.terminal_attempts == 0


def test_due_crossed_after_preparation_cannot_be_sent():
    h = Harness(mode="scheduled", expires=NOW + timedelta(hours=2))
    h.preview_prepare()
    h.now = datetime(2035, 1, 1, 13, 0, 0, tzinfo=timezone.utc)
    assert h.adapter.commit().status == "blocked"
    assert h.terminal_attempts == 0
    assert h.guard.finishes == [("uncertain", False)]


def test_past_schedule_is_rejected_before_mutation():
    h = Harness(mode="scheduled")
    h.now = datetime(2035, 1, 1, 13, 0, 0, tzinfo=timezone.utc)
    assert h.adapter.preview().status == "blocked"
    assert h.guard.commits == 0
    assert h.terminal_attempts == 0


@pytest.mark.parametrize("event", ["mousePressed", "mouseReleased"])
def test_timeout_at_either_pointer_step_is_uncertain_and_never_retried(event):
    h = Harness()
    h.preview_prepare()
    h.driver.fail_on = event
    assert h.adapter.commit().status == "uncertain"
    before = list(h.driver.calls)
    assert h.adapter.commit().status == "uncertain"
    assert h.driver.calls == before
    assert h.terminal_attempts == 1
    assert h.guard.finishes == [("uncertain", False)]


def test_click_alone_is_unknown_not_delivery():
    h = Harness()
    h.preview_prepare()
    result = h.adapter.commit()
    assert result.status == "unknown"
    assert result.message_id is None
    assert h.guard.finishes == [("uncertain", False)]
    assert h.terminal_attempts == 1
    assert h.adapter.commit() == result


@pytest.mark.parametrize("mode", ["immediate", "scheduled"])
def test_only_new_unique_matching_evidence_confirms(mode):
    h = Harness(mode=mode)
    h.preview_prepare()
    h.driver.on_release = h.add_evidence
    result = h.adapter.commit()
    assert result.status == ("sent" if mode == "immediate" else "scheduled")
    assert result.message_id == "new-2"
    assert h.guard.finishes == [(result.status, True)]
    assert h.terminal_attempts == 1
    assert h.adapter.commit() == result


@pytest.mark.parametrize("changes", [
    {"id": "old-1"}, {"id": ""}, {"text": TEXT.replace("\r\n", "\n")},
    {"peer": "other"}, {"outgoing": False}, {"time": ""},
    {"time": "2034-12-31T12:00:00Z"}, {"state": "pending"},
])
def test_evidence_must_be_new_unique_exact_text_peer_time_and_state(changes):
    h = Harness()
    h.preview_prepare()
    h.driver.on_release = lambda: h.add_evidence(**changes)
    assert h.adapter.commit().status == "unknown"
    assert h.guard.finishes == [("uncertain", False)]


def test_scheduled_evidence_must_have_exact_time():
    h = Harness(mode="scheduled")
    h.preview_prepare()
    h.driver.on_release = lambda: h.add_evidence(time="2035-01-01T13:01:00Z")
    assert h.adapter.commit().status == "unknown"


def test_unrelated_second_new_id_prevents_confirmation():
    h = Harness()
    h.preview_prepare()
    def release():
        h.add_evidence()
        h.add_evidence(id="other-id")
    h.driver.on_release = release
    assert h.adapter.commit().status == "unknown"


def test_window_identity_changed_after_terminal_is_not_evidence():
    h = Harness()
    h.preview_prepare()
    def release():
        h.add_evidence()
        h.identity_value = ui.BrowserIdentity("run-1", 41, "window-1", True, True)
    h.driver.on_release = release
    assert h.adapter.commit().status == "unknown"
    assert h.guard.finishes == [("uncertain", False)]
    assert h.terminal_attempts == 1


def test_disappearing_baseline_message_prevents_confirmation():
    h = Harness()
    h.preview_prepare()
    def release():
        h.driver.data["messages"].clear()
        h.add_evidence()
    h.driver.on_release = release
    assert h.adapter.commit().status == "unknown"


def test_finish_failure_after_evidence_is_uncertain_no_repeat():
    h = Harness()
    h.preview_prepare()
    h.guard.fail_finish = True
    h.driver.on_release = h.add_evidence
    assert h.adapter.commit().status == "uncertain"
    assert h.adapter.commit().status == "uncertain"
    assert h.terminal_attempts == 1
    assert h.guard.finishes == [("sent", True)]


def test_concurrent_commit_calls_on_one_object_make_only_one_attempt():
    h = Harness()
    h.preview_prepare()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: h.adapter.commit(), range(8)))
    assert all(result.status == "unknown" for result in results)
    assert h.terminal_attempts == 1
    assert h.guard.finishes == [("uncertain", False)]


def test_guard_core_integration_if_available(tmp_path):
    guard_module = pytest.importorskip("web_search_neo.one_shot_guard")
    h = Harness()
    guard = guard_module.OneShotGuard(tmp_path / "guard.sqlite", clock=lambda: NOW)
    prepared = guard.prepare(h.claims, ttl_seconds=60)
    h.driver.is_authorized = lambda: guard.status(h.claims).status == "dispatching"
    adapter = ui.ParentChatAdapter(
        MappingProxyType(deepcopy(h.claims)), h.binding, driver=h.driver,
        identity=lambda: h.identity_value,
        authorize=lambda: guard.commit(h.claims, prepared.token), finish=guard.finish,
        authorization_expires_at=prepared.expires_at_utc,
        session_lock=h.session_lock, clock=lambda: NOW,
    )
    assert adapter.preview().status == "preview"
    assert adapter.prepare().status == "prepared"
    assert adapter.commit().status == "unknown"
    assert guard.status(h.claims).status == "uncertain"
    with pytest.raises(guard_module.ConflictError):
        guard.commit(h.claims, prepared.token)
    assert h.terminal_attempts == 1


def test_new_adapter_cannot_reuse_guard_token():
    h = Harness()
    second = h.create_adapter()
    assert h.adapter.preview().status == "preview"
    assert second.preview().status == "preview"
    assert h.adapter.prepare().status == "prepared"
    assert second.prepare().status == "uncertain"
    assert h.driver.calls.count("prepare") == 1
    assert h.adapter.commit().status == "unknown"
    assert second.commit().status == "uncertain"
    assert h.terminal_attempts == 1
