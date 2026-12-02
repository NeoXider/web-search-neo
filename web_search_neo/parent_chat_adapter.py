"""Experimental, *fixture-only* one-shot parent-chat UI coordinator.

MAX Web and Telegram Web K have NO verified UI profile here. Both are refused,
for immediate and scheduled delivery. This module is not registered as an MCP
or browser tool. Do not expose its Python dependencies, scripts or binding to a
client. The only executable profile is a deliberately non-routable test fixture;
it is NOT an implementation of either messenger.

The trusted server must create this object with a server-owned immutable preview
intent, a session lock, a trusted browser-identity reader and an ``authorize``
closure that calls guard.commit(intent, token) exactly once. The closure must
return the resulting permit, never a permit supplied by a user. The deadline is
the trusted server's corresponding guard Prepared.expires_at_utc, not a client
value. The adapter then uses only permit.intent. A guard must atomically reject reuse of the token across
objects/processes/restarts. Do not call guard.commit outside this invocation and
then return its already-issued permit from the closure. The optional ``finish``
callback is the guard's finish(permit, outcome=..., confirmed=...).

The one-shot guarantee is one attempted pointer gesture per instance and relies
on the guard for cross-instance/process durability. There is an unavoidable gap
between DOM observation and trusted pointer input; even session locking cannot
stop the person, page or browser from changing underneath the pointer. A click
is never proof of delivery. Any ambiguous result needs manual reconciliation;
there is no retry, including after timeout, process failure or uncertain finish.

Enabling a real messenger requires a separately reviewed, versioned UI profile:
program-owned selectors and origins; verified account/peer/title and child-window
identity; lossless composer handling; native schedule modal, exact zone and UTC
instant (including DST); overlay/hit-testing; and post-action evidence of a new,
server-acknowledged stable message ID with the exact chat, text, time and state.
Lazy history, optimistic local IDs, missing evidence, or unknown UI changes must
remain blocked/unknown. The fixture's mock evidence proves none of these facts for
MAX or Telegram. This module has no real messenger profile to enable.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import re
import threading
from types import MappingProxyType
from typing import Any

# This artificial page is not a MAX/TG selector guess and must never be enabled
# for a real origin. Scripts and selectors are program-owned; text and date are
# data arguments, never concatenated into a script. No terminal click is done by JS.
_FIXTURE_URL = "https://parent-chat-fixture.invalid/"
_SNAPSHOT_SCRIPT = r"""
/* WSN_PARENT_CHAT_FIXTURE_SNAPSHOT_V1 */
const all = s => Array.from(document.querySelectorAll(s));
const one = s => { const a=all(s); return a.length===1 ? a[0] : null; };
const root=one('#wsn-parent-chat-fixture'), peer=one('#wsn-peer'),
      title=one('#wsn-title'), account=one('#wsn-account'),
      editor=one('#wsn-composer'), list=one('#wsn-messages');
if (!root || !peer || !title || !account || !editor || !list) return null;
const modal=one('#wsn-schedule-modal'), due=one('#wsn-due'), zone=one('#wsn-zone');
if (!modal || !due || !zone) return null;
const activeModal=!modal.hidden;
const button=activeModal ? one('#wsn-schedule') : one('#wsn-send');
let point=null, targetReady=false;
if (button) {
  const r=button.getBoundingClientRect();
  const x=r.left+r.width/2, y=r.top+r.height/2;
  const hit=document.elementFromPoint(x,y);
  let visible=true;
  for (let e=button; e; e=e.parentElement) {
    const s=getComputedStyle(e);
    if (s.display==='none' || s.visibility!=='visible' || Number(s.opacity)!==1 || e.hidden) visible=false;
  }
  targetReady=!!(r.width>0 && r.height>0 && x>=0 && y>=0 &&
    x<innerWidth && y<innerHeight && visible && !button.disabled &&
    button.getAttribute('aria-disabled')!=='true' &&
    hit && (hit===button || button.contains(hit)));
  point={x,y};
}
return {origin:location.origin, peer:peer.textContent, title:title.textContent,
  account:account.textContent, composer:editor.value,
  replies:all('[data-wsn-reply]').length,
  attachments:all('[data-wsn-attachment]').length,
  banners:all('[data-wsn-banner]').length,
  modal:activeModal ? 'schedule' : '', due:due ? due.value : '',
  zone:zone ? zone.value : '', target:button ? button.textContent : '',
  target_ready:targetReady, point,
  messages_complete:list.getAttribute('data-complete')==='true',
  messages:all('#wsn-messages [data-message-id]').map(e=>({
    id:e.getAttribute('data-message-id'), text:e.textContent,
    peer:e.getAttribute('data-peer'), time:e.getAttribute('data-time'),
    state:e.getAttribute('data-state'), outgoing:e.getAttribute('data-outgoing')==='true'
  }))};
"""
_PREPARE_SCRIPT = r"""
/* WSN_PARENT_CHAT_FIXTURE_PREPARE_V1: not a terminal action */
const all=s=>Array.from(document.querySelectorAll(s));
const one=s=>{const a=all(s); return a.length===1 ? a[0] : null;};
const root=one('#wsn-parent-chat-fixture'), editor=one('#wsn-composer');
const modal=one('#wsn-schedule-modal'), due=one('#wsn-due'), zone=one('#wsn-zone');
const peer=one('#wsn-peer'), title=one('#wsn-title'), account=one('#wsn-account');
if (location.origin!=='https://parent-chat-fixture.invalid' ||
    !root || !editor || !modal || !due || !zone || !peer || !title || !account ||
    peer.textContent!==arguments[3] || title.textContent!==arguments[4] ||
    account.textContent!==arguments[5] || editor.value!=='' || !modal.hidden ||
    due.value!=='' || zone.value!=='' || all('[data-wsn-reply]').length ||
    all('[data-wsn-attachment]').length || all('[data-wsn-banner]').length) return false;
editor.value=arguments[0]; editor.dispatchEvent(new Event('input',{bubbles:true}));
if (arguments[1] !== '') {
  due.value=arguments[1]; due.dispatchEvent(new Event('input',{bubbles:true}));
  zone.value=arguments[2]; zone.dispatchEvent(new Event('input',{bubbles:true}));
  modal.hidden=false;
}
return true;
"""


@dataclass(frozen=True)
class BrowserIdentity:
    """Trusted bridge/session facts, never data read from the page."""

    browser_run: str
    tab_id: int
    window_id: str
    top_frame: bool
    child_window_open: bool


@dataclass(frozen=True)
class Binding:
    """Server-owned binding, associated with the guarded recipient out of band."""

    browser_run: str
    tab_id: int
    window_id: str
    title: str


@dataclass(frozen=True)
class Preview:
    platform: str
    account: str
    peer: str
    title: str
    text: str
    mode: str
    due_utc: str
    zone: str
    browser_run: str
    tab_id: int
    window_id: str


@dataclass(frozen=True)
class Result:
    status: str
    reason: str
    message_id: str | None = None
    preview: Preview | None = None


_REQUIRED_FIELDS = frozenset({
    "version", "lesson_id", "recipient_id", "platform", "account", "peer",
    "text", "mode", "due_utc", "zone", "revision", "adapter_version",
})


def _intent(value: Mapping[str, object]) -> dict[str, object]:
    """Copy only the known guard claims, without normalising any UTF-8 text."""
    if not isinstance(value, Mapping) or set(value) != _REQUIRED_FIELDS:
        raise ValueError("invalid intent fields")
    result = dict(value)
    if type(result["version"]) is not int or result["version"] != 1:
        raise ValueError("invalid intent version")
    for key in _REQUIRED_FIELDS - {"version"}:
        item = result[key]
        if type(item) is not str:
            raise ValueError("invalid intent claim type")
        item.encode("utf-8", errors="strict")
    if any(not result[key] for key in ("lesson_id", "recipient_id", "platform", "account", "peer", "text", "revision", "adapter_version")):
        raise ValueError("empty intent claim")
    if result["mode"] not in ("immediate", "scheduled"):
        raise ValueError("invalid intent mode")
    # The guard schema binds an instant and zone even for an immediate intent.
    if not result["zone"] or _parse_utc(result["due_utc"]) is None:
        raise ValueError("intent requires UTC datetime and time zone")
    return result


def _parse_utc(value: object) -> datetime | None:
    if (type(value) is not str or re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", value
    ) is None):
        return None
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
        return parsed if parsed.tzinfo is not None else None
    except ValueError:
        return None


def _now(clock: Callable[[], datetime]) -> datetime:
    value = clock()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("clock must return a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _ids(snapshot: dict[str, Any]) -> frozenset[str]:
    if snapshot.get("messages_complete") is not True or type(snapshot.get("messages")) is not list:
        raise ValueError("message inventory is incomplete")
    ids: list[str] = []
    for message in snapshot["messages"]:
        if not isinstance(message, dict) or type(message.get("id")) is not str or not message["id"]:
            raise ValueError("message lacks an ID")
        ids.append(message["id"])
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate message IDs")
    return frozenset(ids)


class ParentChatAdapter:
    """Three-stage coordinator with an intentionally fixture-only UI profile.

    ``preview_intent`` must come from trusted server state, not a mutable request
    dictionary. ``authorize`` is a trusted closure doing guard.commit NOW and
    returns its permit; it is never called more than once per adapter. ``binding``
    and ``identity`` are also server-owned: the server must durably associate the
    expected title and browser binding with this approved recipient/intent; these
    fields are NOT bound by the guard's v1 intent itself. The identity reader must
    read the live bridge, tab, frame and child-window state, not a DOM value. ``session_lock``
    must be the same lock used by every local driver operation on this session.
    ``authorization_expires_at`` must be the trusted guard Prepared expiry for
    this exact intent and token. ``finish`` may be omitted only in a fixture/test
    harness.
    """

    def __init__(
        self,
        preview_intent: Mapping[str, object],
        binding: Binding,
        *,
        driver: Any,
        identity: Callable[[], BrowserIdentity],
        authorize: Callable[[], Any],
        authorization_expires_at: datetime,
        finish: Callable[..., Any] | None = None,
        session_lock: Any,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._preview_intent = MappingProxyType(_intent(preview_intent))
        if (type(binding) is not Binding or
                any(type(value) is not str or not value for value in
                    (binding.browser_run, binding.window_id, binding.title)) or
                type(binding.tab_id) is not int or binding.tab_id <= 0):
            raise ValueError("invalid trusted binding")
        for value in (binding.browser_run, binding.window_id, binding.title):
            value.encode("utf-8", errors="strict")
        if (not isinstance(authorization_expires_at, datetime) or
                authorization_expires_at.tzinfo is None or authorization_expires_at.utcoffset() is None):
            raise ValueError("trusted authorization expiry must be timezone-aware")
        self._authorization_expires_at = authorization_expires_at.astimezone(timezone.utc)
        self._binding = binding
        self._driver = driver
        self._identity = identity
        self._authorize = authorize
        self._finish = finish
        self._session_lock = session_lock
        self._clock = clock
        self._lock = threading.Lock()
        self._phase = "new"
        self._permit: Any = None
        self._claims: Mapping[str, object] | None = None
        self._baseline: frozenset[str] | None = None
        self._result: Result | None = None
        self._finish_called = False

    def _blocked(self, reason: str) -> Result:
        self._phase = "done"
        self._result = Result("blocked", reason)
        return self._result

    def _finish_once(self, outcome: str, confirmed: bool) -> bool:
        if self._finish_called or self._permit is None:
            return False
        self._finish_called = True
        if self._finish is None:
            return True  # Only the fixture is supported; production needs guard.finish.
        try:
            self._finish(self._permit, outcome=outcome, confirmed=confirmed)
            return True
        except Exception:
            return False

    def _identity_ok(self) -> bool:
        current = self._identity()
        expected = self._binding
        return (type(current) is BrowserIdentity and
                type(current.browser_run) is str and current.browser_run == expected.browser_run and
                type(current.tab_id) is int and current.tab_id == expected.tab_id and
                type(current.window_id) is str and current.window_id == expected.window_id and
                current.top_frame is True and current.child_window_open is False)

    def _snapshot(self) -> dict[str, Any]:
        # The URL is asked independently from the bridge/driver, not just the DOM.
        if not self._identity_ok() or self._driver.current_url != _FIXTURE_URL:
            raise ValueError("browser identity or URL mismatch")
        value = self._driver.execute_script(_SNAPSHOT_SCRIPT)
        if not self._identity_ok() or self._driver.current_url != _FIXTURE_URL:
            raise ValueError("browser identity or URL changed during snapshot")
        if not isinstance(value, dict):
            raise ValueError("fixture snapshot unavailable")
        return value

    def _context(self, snapshot: dict[str, Any], claims: Mapping[str, object]) -> bool:
        return (snapshot.get("origin") == "https://parent-chat-fixture.invalid" and
                snapshot.get("peer") == claims["peer"] and
                snapshot.get("title") == self._binding.title and
                snapshot.get("account") == claims["account"] and
                type(snapshot.get("replies")) is int and snapshot["replies"] == 0 and
                type(snapshot.get("attachments")) is int and snapshot["attachments"] == 0 and
                type(snapshot.get("banners")) is int and snapshot["banners"] == 0)

    def _future(self, claims: Mapping[str, object]) -> bool:
        if claims["mode"] == "immediate":
            return True
        due = _parse_utc(claims["due_utc"])
        return due is not None and due > _now(self._clock)

    def preview(self) -> Result:
        """Read-only preview. No authorization or UI mutation happens here."""
        with self._lock, self._session_lock:
            if self._phase != "new":
                return self._result or Result("blocked", "preview is not available in this phase")
            # No selectors for actual messenger UIs have been verified.
            if (self._preview_intent["platform"] != "fixture" or
                    self._preview_intent["adapter_version"] != "fixture-v1"):
                return self._blocked("unsupported UI profile or version: MAX and Telegram are not implemented")
            try:
                snap = self._snapshot()
                if (not self._context(snap, self._preview_intent) or snap.get("composer") != "" or
                        snap.get("modal") != "" or snap.get("due") != "" or snap.get("zone") != "" or
                        not self._future(self._preview_intent)):
                    return self._blocked("preview context, draft, modal or schedule mismatch")
                _ids(snap)
            except Exception:
                return self._blocked("preview observation failed")
            self._phase = "previewed"
            c = self._preview_intent
            b = self._binding
            return Result("preview", "fixture is ready for trusted authorization", preview=Preview(
                c["platform"], c["account"], c["peer"], b.title, c["text"], c["mode"],
                c["due_utc"], c["zone"], b.browser_run, b.tab_id, b.window_id,
            ))

    def prepare(self) -> Result:
        """Consume guard authorization, then prepare the fixture; never send."""
        with self._lock, self._session_lock:
            if self._phase != "previewed":
                return self._result or Result("blocked", "preview required")
            # Mark the attempt before invoking an external closure: a timeout is
            # not permission to call guard.commit again.
            self._phase = "authorizing"
            try:
                self._permit = self._authorize()
                if type(self._permit.intent) is not MappingProxyType:
                    raise ValueError("permit must contain guard's immutable intent")
                self._claims = MappingProxyType(_intent(self._permit.intent))
                if self._claims != self._preview_intent:
                    raise ValueError("permit differs from preview")
                snap = self._snapshot()
                if (not self._context(snap, self._claims) or snap.get("composer") != "" or
                        snap.get("modal") != "" or snap.get("due") != "" or snap.get("zone") != "" or
                        not self._future(self._claims)):
                    raise ValueError("preparation context changed")
                self._baseline = _ids(snap)
                if _now(self._clock) >= self._authorization_expires_at:
                    raise ValueError("authorization expired before preparation")
                due = self._claims["due_utc"] if self._claims["mode"] == "scheduled" else ""
                zone = self._claims["zone"] if self._claims["mode"] == "scheduled" else ""
                if self._driver.execute_script(
                    _PREPARE_SCRIPT, self._claims["text"], due, zone,
                    self._claims["peer"], self._binding.title, self._claims["account"],
                ) is not True:
                    raise ValueError("fixture preparation failed")
                prepared = self._snapshot()
                if not self._ready(prepared):
                    raise ValueError("prepared state differs from authorized intent")
            except Exception:
                self._finish_once("uncertain", False)
                self._phase = "done"
                self._result = Result("uncertain", "authorization or preparation failed; do not retry")
                return self._result
            self._phase = "prepared"
            return Result("prepared", "fixture prepared; no terminal event yet")

    def _ready(self, snap: dict[str, Any]) -> bool:
        claims = self._claims
        if claims is None or self._baseline is None or not self._context(snap, claims):
            return False
        if (snap.get("composer") != claims["text"] or not self._future(claims) or
                _now(self._clock) >= self._authorization_expires_at):
            return False
        if claims["mode"] == "scheduled":
            if (snap.get("modal") != "schedule" or snap.get("due") != claims["due_utc"] or
                    snap.get("zone") != claims["zone"] or snap.get("target") != "Schedule"):
                return False
        elif snap.get("modal") != "" or snap.get("due") != "" or snap.get("zone") != "" or snap.get("target") != "Send":
            return False
        if snap.get("target_ready") is not True or _ids(snap) != self._baseline:
            return False
        point = snap.get("point")
        if not isinstance(point, dict):
            return False
        return all(type(point.get(k)) in (int, float) and math.isfinite(point[k]) and point[k] >= 0 for k in ("x", "y"))

    def _evidence(self, snap: dict[str, Any], clicked_at: datetime) -> str | None:
        assert self._claims is not None and self._baseline is not None
        if not self._context(snap, self._claims):
            return None
        current_ids = _ids(snap)
        if not self._baseline.issubset(current_ids):
            return None
        new_ids = current_ids - self._baseline
        if len(new_ids) != 1:
            return None
        msg_id = next(iter(new_ids))
        message = next(m for m in snap["messages"] if m["id"] == msg_id)
        stamp = _parse_utc(message.get("time"))
        if (message.get("text") != self._claims["text"] or
                message.get("peer") != self._claims["peer"] or
                message.get("outgoing") is not True or stamp is None):
            return None
        if self._claims["mode"] == "scheduled":
            if message.get("state") != "scheduled" or stamp != _parse_utc(self._claims["due_utc"]):
                return None
        elif message.get("state") != "sent" or not (clicked_at <= stamp <= _now(self._clock)):
            return None
        return msg_id

    def commit(self) -> Result:
        """Attempt at most one trusted pointer gesture; never automatically retry."""
        with self._lock, self._session_lock:
            if self._phase != "prepared":
                return self._result or Result("blocked", "preparation required")
            try:
                snap = self._snapshot()
                if not self._ready(snap):
                    self._finish_once("uncertain", False)
                    return self._blocked("final safety checks failed; do not retry")
                clicked_at = _now(self._clock)
                if clicked_at >= self._authorization_expires_at:
                    self._finish_once("uncertain", False)
                    return self._blocked("authorization expired; do not retry")
                if (self._claims["mode"] == "scheduled" and
                        _parse_utc(self._claims["due_utc"]) <= clicked_at):
                    self._finish_once("uncertain", False)
                    return self._blocked("scheduled deadline passed; do not retry")
            except Exception:
                self._finish_once("uncertain", False)
                return self._blocked("final observation failed; do not retry")
            # From here even a timeout can mean the press/release reached Chrome.
            # Set the latch before the first CDP input; never re-enter this branch.
            self._phase = "terminal_attempted"
            self._result = Result("uncertain", "terminal event may have occurred; reconcile manually")
            point = snap["point"]
            try:
                self._driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
                    "type": "mousePressed", "x": point["x"], "y": point["y"],
                    "button": "left", "buttons": 1, "clickCount": 1,
                })
                self._driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
                    "type": "mouseReleased", "x": point["x"], "y": point["y"],
                    "button": "left", "buttons": 0, "clickCount": 1,
                })
            except Exception:
                self._finish_once("uncertain", False)
                self._phase = "done"
                return self._result
            try:
                evidence = self._evidence(self._snapshot(), clicked_at)
            except Exception:
                evidence = None
            if evidence is None:
                self._finish_once("uncertain", False)
                self._result = Result("unknown", "no conclusive new message evidence; reconcile manually")
            else:
                outcome = "scheduled" if self._claims["mode"] == "scheduled" else "sent"
                if self._finish_once(outcome, True):
                    self._result = Result(outcome, "new fixture message observed after terminal event", evidence)
                else:
                    self._result = Result("uncertain", "evidence found but guard completion failed; reconcile manually")
            self._phase = "done"
            return self._result
