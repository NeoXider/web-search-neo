from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from web_search_neo import bridge_auth
from web_search_neo import bridge_daemon
from web_search_neo import browser_tools
from web_search_neo import process_probe
from web_search_neo import chrome_bridge
from web_search_neo import main
from web_search_neo.bridge_daemon import BridgeDaemon
from web_search_neo.chrome_bridge import CHROME_EXTENSION_ID, ChromeBridge, ChromeBridgeDriver, ChromeBridgeElement, ChromeBridgeError


TEST_TOKEN = "a1" * 32
OTHER_TOKEN = "b2" * 32
NODE = shutil.which("node")
PROJECT_ROOT = Path(__file__).resolve().parents[1]
EXTENSION_DIR = Path(__file__).resolve().parents[1] / "chrome-extension"
EVENTS_MODULE = (EXTENSION_DIR / "events.js").as_uri()
SERVICE_WORKER_MODULE = (EXTENSION_DIR / "service-worker.js").as_uri()
requires_node = pytest.mark.skipif(
    NODE is None, reason="node is required to exercise the extension helpers"
)

# Enough of Chrome for service-worker.js to load and connect outside a browser:
# a socket that records what it was told to send, a token file the test owns,
# and a session store, alarm shelf and timer log the reconnect schedule lands in.
_WORKER_STUBS = """
import * as fs from "node:fs";

const sockets = [];
const TOKEN = "a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1";
let tokenSource = null;
let fetchCalls = 0;
const noop = () => {};
const listeners = {};
const listener = name => ({
  addListener: handler => { (listeners[name] = listeners[name] || []).push(handler); },
});
const sessionStore = {};
const localStore = {};
const alarms = [];
const timers = [];
let reloads = 0;
const realSetTimeout = globalThis.setTimeout;
const realClearTimeout = globalThis.clearTimeout;

globalThis.setTimeout = (handler, ms, ...rest) => {
  const id = realSetTimeout(handler, ms, ...rest);
  timers.push({ms, id});
  return id;
};

globalThis.__sockets = sockets;
globalThis.__setToken = source => { tokenSource = source; };
globalThis.__fetchCalls = () => fetchCalls;
globalThis.__fire = (name, ...detail) => (listeners[name] || []).forEach(handler => handler(...detail));
globalThis.__seedSession = items => Object.assign(sessionStore, items);
globalThis.__seedLocal = items => Object.assign(localStore, items);
globalThis.__session = () => sessionStore;
globalThis.__local = () => localStore;
globalThis.__message = request => new Promise((resolve, reject) => {
  const handlers = listeners.runtimeMessage || [];
  if (!handlers.length) return reject(new Error("no runtime message listener"));
  const timer = realSetTimeout(() => reject(new Error("message response timed out")), 3000);
  const sendResponse = value => {
    realClearTimeout(timer);
    resolve(value);
  };
  for (const handler of handlers) {
    if (handler(request, {}, sendResponse) !== false) return;
  }
  realClearTimeout(timer);
  reject(new Error("message was not handled"));
});
globalThis.__alarms = () => alarms.slice();
globalThis.__reloads = () => reloads;
// Forget (and cancel) whatever was already pending so the next assertion reads
// exactly one scheduling decision.
globalThis.__resetSchedule = () => {
  for (const timer of timers) realClearTimeout(timer.id);
  timers.length = 0;
  alarms.length = 0;
};
globalThis.__scheduledWait = () => {
  if (alarms.length) return Math.round(alarms[alarms.length - 1].delayInMinutes * 60000);
  return timers.length ? timers[timers.length - 1].ms : null;
};
globalThis.__sleep = ms => new Promise(resolve => realSetTimeout(resolve, ms));
globalThis.__waitFor = async (check, label) => {
  for (let attempt = 0; attempt < 300; attempt += 1) {
    if (check()) return;
    await globalThis.__sleep(10);
  }
  throw new Error("timed out waiting for " + label);
};
globalThis.__hmac = async (token, message) => {
  const encoder = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", encoder.encode(token),
    {name: "HMAC", hash: "SHA-256"}, false, ["sign"]);
  const signed = await crypto.subtle.sign("HMAC", key, encoder.encode(message));
  return [...new Uint8Array(signed)].map(byte => byte.toString(16).padStart(2, "0")).join("");
};

// The daemon's half of the protocol-2 handshake, driven against a FakeSocket:
// a challenge signed with `token`, then - once the worker answered it - the ack.
globalThis.__handshake = async (socket, token, serverNonce = "5e".repeat(16)) => {
  const hello = JSON.parse(socket.sent[0]);
  socket.onmessage({data: JSON.stringify({
    type: "challenge", protocol: hello.protocol, nonce: serverNonce,
    proof: await globalThis.__hmac(token, "wsn-bridge-server|" + hello.nonce + "|" + serverNonce),
  })});
  await globalThis.__waitFor(() => socket.sent.length > 1 || socket.readyState !== 1, "the auth frame");
  const auth = socket.sent.length > 1 ? JSON.parse(socket.sent[1]) : null;
  if (auth) socket.onmessage({data: JSON.stringify({type: "hello_ack", protocol: hello.protocol})});
  return {hello, auth, serverNonce};
};

globalThis.fetch = async () => {
  fetchCalls += 1;
  if (tokenSource === null) throw new TypeError("bridge-token.js is missing");
  const body = tokenSource;
  return {
    ok: true, status: 200,
    text: async () => body,
    arrayBuffer: async () => new TextEncoder().encode(body).buffer,
  };
};

class FakeSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 3;
  constructor(url) {
    this.url = url;
    this.readyState = FakeSocket.OPEN;
    this.sent = [];
    sockets.push(this);
  }
  send(data) { this.sent.push(data); }
  close() { this.readyState = FakeSocket.CLOSED; }
}
globalThis.WebSocket = FakeSocket;

globalThis.chrome = {
  runtime: {
    id: "stub-extension-id",
    getURL: path => "chrome-extension://stub/" + path,
    getManifest: () => ({version: "0.0.0-test"}),
    reload: () => { reloads += 1; },
    onInstalled: listener("installed"),
    onStartup: listener("startup"),
    onMessage: listener("runtimeMessage"),
  },
  action: {
    setBadgeBackgroundColor: noop,
    setBadgeText: noop,
    setTitle: noop,
    onClicked: listener("clicked"),
  },
  alarms: {
    create: (name, info) => { alarms.push({name, ...info}); },
    clear: async () => true,
    onAlarm: listener("alarm"),
  },
  storage: {
    local: {
      get: async key => (key in localStore ? {[key]: localStore[key]} : {}),
      set: async items => { Object.assign(localStore, items); },
    },
    session: {
      get: async key => (key in sessionStore ? {[key]: sessionStore[key]} : {}),
      set: async items => { Object.assign(sessionStore, items); },
    },
  },
  debugger: {
    onEvent: listener("debuggerEvent"),
    onDetach: listener("debuggerDetach"),
    attach: async () => {},
    detach: async () => {},
    sendCommand: async () => ({}),
  },
  tabs: {
    onRemoved: listener("tabRemoved"),
    query: async () => [],
    get: async tabId => ({id: tabId, active: false}),
    update: async () => ({}),
  },
  tabGroups: {query: async () => []},
  windows: {getAll: async () => [], update: async () => ({})},
};
"""


def _node_eval(body: str):
    """Run one snippet against chrome-extension/events.js and decode its result."""
    module = (
        f"import * as events from {json.dumps(EVENTS_MODULE)};\n"
        f"const result = await (async () => {{\n{body}\n}})();\n"
        "process.stdout.write(JSON.stringify(result ?? null));\n"
    )
    completed = subprocess.run(
        [NODE, "--input-type=module", "-e", module],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _node_worker_eval(body: str, prelude: str = ""):
    """Run one snippet against service-worker.js with Chrome stubbed out.

    `prelude` runs before the import, which is the only moment a test can shape
    the world the worker wakes up in: a Chrome without the alarms permission, or
    a session store left behind by a worker Chrome has already evicted.
    """
    module = (
        _WORKER_STUBS
        + f"{prelude}\n"
        + f"const worker = await import({json.dumps(SERVICE_WORKER_MODULE)});\n"
        + f"const result = await (async () => {{\n{body}\n}})();\n"
        + "fs.writeSync(1, JSON.stringify(result ?? null));\n"
        # Keepalive and reconnect timers keep the loop alive; the answer is written.
        + "process.exit(0);\n"
    )
    completed = subprocess.run(
        [NODE, "--input-type=module", "-e", module],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


@requires_node
def test_bounded_navigation_waits_for_new_document_and_respects_strict_default():
    module = (EXTENSION_DIR / "tab-groups.js").as_uri()
    outcome = _node_eval(
        "const {navigateTab} = await import(" + json.dumps(module) + ");\n" + """
        globalThis.chrome = {tabs: {}, tabGroups: {query: async () => []}};
        const base = "https://example.test/";
        const listener = new Set();
        let elapsed, updated, notification, mode;
        Date.now = () => elapsed;
        setTimeout = (fn, ms) => { elapsed += ms; fn(); };
        chrome.tabs.onUpdated = {
          addListener: fn => listener.add(fn),
          removeListener: fn => listener.delete(fn),
        };
        chrome.tabs.update = async () => { updated = true; };
        chrome.tabs.get = async id => {
          if (!updated) return {id, url: base + "page", status: "complete"};
          if (mode === "reload") {
            if (!notification && elapsed >= 300) {
              for (const fn of listener) {
                fn(id, {status: "loading"});
                fn(id, {status: "complete"});
              }
              notification = true;
            }
            return {id, url: base + "page", status: "complete"};
          }
          if (elapsed < 200) {
            const status = mode === "legacy" ? "loading" : "complete";
            return {id, url: base + "page", status, pendingUrl: base + "requested"};
          }
          return {id, url: base + "redirect", status: elapsed < 2000 ? "loading" : "complete"};
        };
        const run = async (scenario, address, budget, wait) => {
          elapsed = 0;
          updated = notification = false;
          mode = scenario;
          const tab = await navigateTab(7, base + address, budget, wait);
          return {elapsed, committed: tab.navigation_committed, url: tab.url,
                  status: tab.status, listeners: listener.size};
        };
        return {
          eager: await run("redirect", "requested", 500, "interactive"),
          strict: await run("redirect", "requested", 500, "complete"),
          prior: await run("reload", "page", 250, "interactive"),
          reload: await run("reload", "page", 500, "interactive"),
          legacy: await run("legacy", "requested"),
        };
        """
    )
    assert outcome["eager"] == {
        "elapsed": 200, "committed": True, "url": "https://example.test/redirect",
        "status": "loading", "listeners": 0,
    }
    assert outcome["strict"]["elapsed"] == 500 and outcome["strict"]["status"] == "loading"
    assert outcome["prior"]["elapsed"] == 250 and outcome["prior"]["committed"] is False
    assert outcome["reload"]["elapsed"] == 300 and outcome["reload"]["committed"] is True
    assert outcome["legacy"]["elapsed"] == 2000 and outcome["legacy"]["status"] == "complete"


def answer_error(answer: dict) -> str | None:
    """The error out of a companion result frame, so a failure says what it was."""
    return answer.get("error")


def _free_port() -> int:
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        return int(candidate.getsockname()[1])


def _capture_daemon_spawn(monkeypatch):
    captured = {}

    def popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(chrome_bridge.subprocess, "Popen", popen)
    return captured


def test_windows_daemon_bypasses_a_venv_redirector_without_a_console(
    tmp_path, monkeypatch
) -> None:
    base = tmp_path / "base" / "python.exe"
    base.parent.mkdir()
    base.touch()
    pythonw = base.with_name("pythonw.exe")
    pythonw.touch()
    venv_pythonw = str(tmp_path / ".venv" / "Scripts" / "pythonw.exe")
    captured = _capture_daemon_spawn(monkeypatch)
    monkeypatch.setattr(chrome_bridge, "_IS_WINDOWS", True)
    monkeypatch.setattr(chrome_bridge.sys, "executable", venv_pythonw)
    monkeypatch.setattr(chrome_bridge.sys, "_base_executable", str(base))
    monkeypatch.setattr(chrome_bridge.sys, "prefix", str(tmp_path / ".venv"))
    monkeypatch.setattr(chrome_bridge.sys, "base_prefix", str(base.parent))

    chrome_bridge.spawn_bridge_daemon(18765)

    assert captured["command"] == [
        str(pythonw),
        "-m",
        chrome_bridge.DAEMON_MODULE,
        "--bridge",
    ]
    options = captured["kwargs"]
    assert options["env"]["__PYVENV_LAUNCHER__"] == venv_pythonw
    assert options["env"]["WEB_SEARCH_NEO_BRIDGE_PORT"] == "18765"
    # Breaking away from the MCP client's kill-on-close job keeps the daemon
    # alive after this server exits.
    assert options["creationflags"] == (
        chrome_bridge.CREATE_NO_WINDOW | process_probe.CREATE_BREAKAWAY_FROM_JOB
    )
    assert "start_new_session" not in options
    assert options["stdin"] is subprocess.DEVNULL
    assert options["stdout"] is subprocess.DEVNULL
    assert options["stderr"] is subprocess.DEVNULL
    assert options["close_fds"] is True


def test_windows_daemon_uses_the_base_console_interpreter_as_a_safe_fallback(
    tmp_path, monkeypatch
) -> None:
    base = tmp_path / "base" / "python.exe"
    base.parent.mkdir()
    base.touch()
    venv_python = str(tmp_path / ".venv" / "Scripts" / "python.exe")
    captured = _capture_daemon_spawn(monkeypatch)
    monkeypatch.setattr(chrome_bridge, "_IS_WINDOWS", True)
    monkeypatch.setattr(chrome_bridge.sys, "executable", venv_python)
    monkeypatch.setattr(chrome_bridge.sys, "_base_executable", str(base))
    monkeypatch.setattr(chrome_bridge.sys, "prefix", str(tmp_path / ".venv"))
    monkeypatch.setattr(chrome_bridge.sys, "base_prefix", str(base.parent))

    chrome_bridge.spawn_bridge_daemon(18766)

    assert captured["command"][0] == str(base)
    assert captured["kwargs"]["creationflags"] & chrome_bridge.CREATE_NO_WINDOW
    assert captured["kwargs"]["env"]["__PYVENV_LAUNCHER__"] == venv_python


def test_windows_daemon_starts_plainly_when_the_job_forbids_breakaway(monkeypatch) -> None:
    calls = []

    def fake_popen(command, **kwargs):
        calls.append(kwargs["creationflags"])
        if kwargs["creationflags"] & process_probe.CREATE_BREAKAWAY_FROM_JOB:
            raise PermissionError(5, "Access is denied")
        return object()

    monkeypatch.setattr(process_probe.subprocess, "Popen", fake_popen)

    process_probe.popen_detached(["daemon"], windows=True, windows_flags=chrome_bridge.CREATE_NO_WINDOW)

    assert calls == [
        chrome_bridge.CREATE_NO_WINDOW | process_probe.CREATE_BREAKAWAY_FROM_JOB,
        chrome_bridge.CREATE_NO_WINDOW,
    ]


def test_daemon_entry_is_the_packaged_main_module() -> None:
    assert chrome_bridge.DAEMON_ENTRY == Path(main.__file__).resolve()
    assert chrome_bridge._daemon_entry_version() == main.__version__


def test_posix_daemon_launch_is_unchanged(monkeypatch) -> None:
    captured = _capture_daemon_spawn(monkeypatch)
    monkeypatch.setattr(chrome_bridge, "_IS_WINDOWS", False)
    monkeypatch.setattr(chrome_bridge.sys, "executable", "/opt/venv/bin/python")
    monkeypatch.delenv("__PYVENV_LAUNCHER__", raising=False)

    chrome_bridge.spawn_bridge_daemon(18767)

    assert captured["command"][0] == "/opt/venv/bin/python"
    options = captured["kwargs"]
    assert options["start_new_session"] is True
    assert "creationflags" not in options
    assert "__PYVENV_LAUNCHER__" not in options["env"]


def _companion_socket(port: int):
    return connect(
        f"ws://127.0.0.1:{port}",
        origin=f"chrome-extension://{CHROME_EXTENSION_ID}",
    )


def _hello(
    nonce: str = "0f" * 16,
    role: str | None = "extension",
    run: str | None = None,
    code_hash: str | None = None,
    protocol: int | None = None,
) -> str:
    message: dict = {
        "type": "hello",
        "protocol": bridge_daemon.PROTOCOL if protocol is None else protocol,
        "browser": {"name": "Test Chrome", "extension_version": "1.34.0"},
        "nonce": nonce,
    }
    if role is not None:
        message["role"] = role
    # Left out entirely by default, because that is what a companion older than
    # 1.3.2 sends and the daemon has to keep serving it.
    if run is not None:
        message["browser"]["browser_run"] = run
    if code_hash is not None:
        message["browser"]["code_hash"] = code_hash
    return json.dumps(message)


def _handshake(
    websocket,
    token: str | None = TEST_TOKEN,
    nonce: str = "0f" * 16,
    role: str | None = "extension",
    run: str | None = None,
) -> dict:
    """The peer half of protocol 2 over a raw socket; returns the hello_ack.

    The daemon's proof is checked with ``TEST_TOKEN`` whatever ``token`` the
    peer then signs with, so a test can present a wrong secret.
    """
    websocket.send(_hello(nonce, role=role, run=run))
    challenge = json.loads(websocket.recv(timeout=5.0))
    assert challenge["type"] == "challenge", challenge
    assert "token" not in challenge
    server_nonce = challenge["nonce"]
    auth: dict = {"type": "auth"}
    if token is not None:
        auth["proof"] = bridge_auth.sign(
            token, bridge_auth.client_proof_message(server_nonce, nonce)
        )
    websocket.send(json.dumps(auth))
    return json.loads(websocket.recv(timeout=5.0))


@contextlib.contextmanager
def _running_daemon(port: int | None = None, **kwargs):
    """A daemon on a port of its own, always stopped again."""
    daemon = BridgeDaemon(port=port or _free_port(), token=TEST_TOKEN, **kwargs)
    daemon.start()
    assert daemon.startup_error is None, daemon.startup_error
    try:
        yield daemon
    finally:
        daemon.shutdown()


@contextlib.contextmanager
def _attached_client(daemon: BridgeDaemon, **kwargs):
    """An MCP server's side of the bridge, pointed at one daemon that is already up."""
    kwargs.setdefault("spawn", False)
    client = ChromeBridge(port=daemon.port, token=TEST_TOKEN, **kwargs)
    client.start()
    try:
        yield client
    finally:
        client.shutdown()


def test_default_profile_broker_uses_existing_daemon_without_starting(monkeypatch) -> None:
    from web_search_neo import chrome_availability

    calls = []

    def broker(mode, wait_seconds, connected):
        calls.append((mode, wait_seconds, connected()))
        return True

    monkeypatch.setattr(chrome_availability, "broker_default_profile", broker)
    with _running_daemon() as daemon, _attached_client(daemon) as client:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not client.status(0.0)["daemon"]["linked"]:
            time.sleep(0.01)
        assert client.status(0.0)["daemon"]["linked"]
        monkeypatch.setattr(client, "start", lambda: pytest.fail("broker must not start the daemon"))

        assert client.launch_default_profile("hidden", 1.0) is True
        assert calls == [("hidden", 1.0, False)]
        monkeypatch.setattr(chrome_bridge, "current_profile_forbidden", lambda: True)
        with pytest.raises(ChromeBridgeError, match="WSN_FORBID_CURRENT_PROFILE"):
            client.launch_default_profile("hidden", 1.0)
        assert len(calls) == 1


def test_default_profile_broker_without_link_never_starts_daemon(monkeypatch) -> None:
    client = ChromeBridge(port=_free_port(), token=TEST_TOKEN, spawn=False)
    monkeypatch.setattr(client, "start", lambda: pytest.fail("broker must not start the daemon"))
    with pytest.raises(ChromeBridgeError, match="No bridge daemon is linked"):
        client.launch_default_profile("hidden", 1.0)


class _FakeCompanion:
    """The extension's half of the protocol, driven by a test instead of Chrome."""

    def __init__(
        self,
        port: int,
        nonce: str = "0f" * 16,
        run: str | None = None,
        code_hash: str | None = None,
    ) -> None:
        self.socket = _companion_socket(port)
        websocket = self.socket
        websocket.send(_hello(nonce, run=run, code_hash=code_hash))
        challenge = json.loads(websocket.recv(timeout=5.0))
        # The challenge proves the daemon knows the same secret, not just the port.
        assert bridge_auth.verify(
            TEST_TOKEN,
            bridge_auth.server_proof_message(nonce, challenge["nonce"]),
            challenge["proof"],
        )
        proof = bridge_auth.sign(
            TEST_TOKEN, bridge_auth.client_proof_message(challenge["nonce"], nonce)
        )
        websocket.send(json.dumps({"type": "auth", "proof": proof}))
        acknowledgement = json.loads(websocket.recv(timeout=5.0))
        assert acknowledgement["type"] == "hello_ack"

    def take_command(self, timeout: float = 5.0) -> dict:
        return json.loads(self.socket.recv(timeout=timeout))

    def answer(self, command: dict, result) -> None:
        self.socket.send(
            json.dumps({"type": "result", "id": command["id"], "result": result})
        )

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.socket.close()


def test_bridge_round_trip_accepts_extension_protocol() -> None:
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port)
        try:
            with _attached_client(daemon) as client:
                assert client.wait_connected(2.0)

                answers: list = []
                caller = threading.Thread(
                    target=lambda: answers.append(client.request("tabs.list", timeout=10.0))
                )
                caller.start()
                command = companion.take_command()
                assert command["type"] == "command" and command["method"] == "tabs.list"
                companion.answer(command, {"method": command["method"]})
                caller.join(timeout=5.0)
                assert answers == [{"method": "tabs.list"}]
        finally:
            companion.close()


@pytest.mark.parametrize("role", ["extension", "client"])
@pytest.mark.parametrize("token", [None, OTHER_TOKEN, "not-a-token"])
def test_bridge_rejects_a_client_without_the_shared_token(token, role) -> None:
    with _running_daemon() as daemon:
        with _companion_socket(daemon.port) as websocket:
            with pytest.raises(ConnectionClosed) as rejection:
                _handshake(websocket, token, role=role)
        closed = rejection.value.rcvd
        assert closed.code == 1008
        assert "token mismatch" in closed.reason
        assert "chrome://extensions" in closed.reason
        assert daemon.connected is False
        assert daemon.client_count == 0


def test_a_hello_without_a_role_is_not_taken_for_the_extension() -> None:
    with _running_daemon() as daemon:
        with _companion_socket(daemon.port) as websocket:
            websocket.send(_hello(role=None))
            with pytest.raises(ConnectionClosed) as rejection:
                websocket.recv(timeout=5.0)
        assert rejection.value.rcvd.code == 1008
        assert "role" in rejection.value.rcvd.reason
        assert daemon.connected is False


def test_the_extension_role_requires_the_companion_origin() -> None:
    with _running_daemon() as daemon:
        with connect(f"ws://127.0.0.1:{daemon.port}") as websocket:
            websocket.send(_hello(role="extension"))
            with pytest.raises(ConnectionClosed) as rejection:
                websocket.recv(timeout=5.0)
        assert rejection.value.rcvd.code == 1008
        assert "origin" in rejection.value.rcvd.reason
        assert daemon.connected is False


def test_an_old_protocol_companion_is_told_to_update() -> None:
    with _running_daemon() as daemon:
        with _companion_socket(daemon.port) as websocket:
            websocket.send(
                json.dumps({"type": "hello", "protocol": 1, "token": TEST_TOKEN, "nonce": "0f" * 16})
            )
            with pytest.raises(ConnectionClosed) as rejection:
                websocket.recv(timeout=5.0)
        reason = rejection.value.rcvd.reason
        assert f"bridge protocol {bridge_daemon.PROTOCOL}" in reason
        assert "reload the companion" in reason


def test_the_daemon_proves_itself_before_the_peer_answers() -> None:
    """A squatter on the port must learn nothing: the peer checks the daemon first."""
    with _running_daemon() as daemon:
        with _companion_socket(daemon.port) as websocket:
            websocket.send(_hello("1c" * 16))
            challenge = json.loads(websocket.recv(timeout=5.0))
        assert challenge["type"] == "challenge"
        assert TEST_TOKEN not in json.dumps(challenge)
        assert bridge_auth.verify(
            TEST_TOKEN,
            bridge_auth.server_proof_message("1c" * 16, challenge["nonce"]),
            challenge["proof"],
        )
        # The direction label keeps the daemon's proof from passing as a peer's.
        assert not bridge_auth.verify(
            TEST_TOKEN,
            bridge_auth.client_proof_message(challenge["nonce"], "1c" * 16),
            challenge["proof"],
        )


def test_the_client_never_puts_the_token_on_the_wire_and_checks_the_daemon() -> None:
    """ChromeBridge must hang up on a peer that cannot prove the secret."""

    class _Squatter:
        def __init__(self) -> None:
            self.sent: list[str] = []
            self.closed: list[tuple[int, str]] = []
            self.replies = [json.dumps({"type": "challenge", "nonce": "9" * 32, "proof": "0" * 64})]

        def send(self, text: str) -> None:
            self.sent.append(text)

        def recv(self, timeout: float | None = None):
            return self.replies.pop(0)

        def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed.append((code, reason))

    client = ChromeBridge(port=_free_port(), token=TEST_TOKEN, spawn=False, start_timeout=0.1)
    try:
        squatter = _Squatter()
        with pytest.raises(ChromeBridgeError, match="did not prove"):
            client._handshake(squatter)
        assert len(squatter.sent) == 1, "nothing but the hello may reach an unproven peer"
        assert TEST_TOKEN not in squatter.sent[0]
        assert json.loads(squatter.sent[0])["role"] == "client"
        assert squatter.closed and "token mismatch" in squatter.closed[0][1].lower()
    finally:
        client.shutdown()


def test_a_daemon_that_outlived_a_rotated_secret_accepts_the_new_one(tmp_path, monkeypatch) -> None:
    """Rotating the token must not require hunting down the running daemon.

    The documented way to retire a secret is to delete the file and let the next
    start mint another. A daemon that cached what it read at startup would
    refuse every peer for as long as it ran.
    """
    token_file = tmp_path / "bridge-token"
    monkeypatch.setattr(bridge_auth, "token_path", lambda: token_file)
    monkeypatch.setattr(bridge_auth, "EXTENSION_TOKEN_FILE", tmp_path / "bridge-token.js")
    token_file.write_text(TEST_TOKEN, encoding="utf-8")

    # token=None makes the daemon own the on-disk secret, as it does in real use.
    daemon = BridgeDaemon(port=_free_port())
    daemon.start()
    assert daemon.startup_error is None, daemon.startup_error
    try:
        with _companion_socket(daemon.port) as websocket:
            assert _handshake(websocket, TEST_TOKEN)["type"] == "hello_ack"

        token_file.write_text(OTHER_TOKEN, encoding="utf-8")

        with _companion_socket(daemon.port) as websocket:
            websocket.send(_hello())
            challenge = json.loads(websocket.recv(timeout=5.0))
            # Signed with the new secret already, so a new-secret peer accepts it.
            assert bridge_auth.verify(
                OTHER_TOKEN,
                bridge_auth.server_proof_message("0f" * 16, challenge["nonce"]),
                challenge["proof"],
            )
            proof = bridge_auth.sign(
                OTHER_TOKEN, bridge_auth.client_proof_message(challenge["nonce"], "0f" * 16)
            )
            websocket.send(json.dumps({"type": "auth", "proof": proof}))
            assert json.loads(websocket.recv(timeout=5.0))["type"] == "hello_ack"

        # Adopting the newer secret must retire the old one, not widen the door.
        with _companion_socket(daemon.port) as websocket:
            with pytest.raises(ConnectionClosed) as rejection:
                _handshake(websocket, TEST_TOKEN)
        assert rejection.value.rcvd.code == 1008
    finally:
        daemon.shutdown()


def test_bridge_rejects_a_hello_without_a_nonce() -> None:
    with _running_daemon() as daemon:
        with _companion_socket(daemon.port) as websocket:
            websocket.send(
                json.dumps({"type": "hello", "protocol": bridge_daemon.PROTOCOL, "role": "extension"})
            )
            with pytest.raises(ConnectionClosed) as rejection:
                websocket.recv(timeout=5.0)
        assert rejection.value.rcvd.code == 1008
        assert "nonce" in rejection.value.rcvd.reason
        assert daemon.connected is False


def test_a_newer_authenticated_companion_replaces_the_previous_one() -> None:
    answers: list = []
    with _running_daemon() as daemon:
        first = _companion_socket(daemon.port)
        assert _handshake(first)["type"] == "hello_ack"
        assert daemon.connected

        second = _FakeCompanion(daemon.port, nonce="abcd" * 8)
        with pytest.raises(ConnectionClosed):
            first.recv(timeout=5.0)

        with _attached_client(daemon) as client:
            assert client.wait_connected(2.0)
            caller = threading.Thread(
                target=lambda: answers.append(client.request("tabs.list", timeout=10.0))
            )
            caller.start()
            command = second.take_command()
            second.answer(command, ["second"])
            caller.join(timeout=5.0)
            assert answers == [["second"]]
        second.close()
        first.close()


def test_sign_and_verify_reject_tampering() -> None:
    proof = bridge_auth.sign(TEST_TOKEN, "nonce-1")
    assert bridge_auth.verify(TEST_TOKEN, "nonce-1", proof)
    assert not bridge_auth.verify(TEST_TOKEN, "nonce-2", proof)
    assert not bridge_auth.verify(OTHER_TOKEN, "nonce-1", proof)
    assert not bridge_auth.verify(TEST_TOKEN, "nonce-1", proof[:-1] + ("0" if proof[-1] != "0" else "1"))
    assert not bridge_auth.verify(TEST_TOKEN, "nonce-1", proof.upper())
    assert not bridge_auth.verify(TEST_TOKEN, "nonce-1", None)
    assert not bridge_auth.verify(TEST_TOKEN, "nonce-1", "proof-é")
    assert bridge_auth.token_matches(TEST_TOKEN, TEST_TOKEN)
    assert not bridge_auth.token_matches(TEST_TOKEN, OTHER_TOKEN)
    assert not bridge_auth.token_matches(TEST_TOKEN, None)


def test_load_or_create_token_is_stable_across_calls(tmp_path, monkeypatch) -> None:
    target = tmp_path / "bridge-token"
    monkeypatch.setattr(bridge_auth, "token_path", lambda: target)

    minted = bridge_auth.load_or_create_token()
    assert bridge_auth.is_token(minted)
    assert bridge_auth.load_or_create_token() == minted
    assert target.read_text(encoding="utf-8").strip() == minted

    target.write_text("truncated-secret", encoding="utf-8")
    replaced = bridge_auth.load_or_create_token()
    assert bridge_auth.is_token(replaced) and replaced != minted


def test_write_extension_token_emits_a_module_and_refuses_junk(tmp_path, monkeypatch) -> None:
    target = tmp_path / "extension" / "bridge-token.js"
    monkeypatch.setattr(bridge_auth, "EXTENSION_TOKEN_FILE", target)

    assert bridge_auth.write_extension_token(TEST_TOKEN) == target
    assert target.read_text(encoding="utf-8") == f'export const BRIDGE_TOKEN = "{TEST_TOKEN}";\n'
    with pytest.raises(ValueError):
        bridge_auth.write_extension_token('"; fetch("http://evil.test"); //')


@requires_node
def test_web_crypto_hmac_matches_the_python_signature() -> None:
    token, nonce = TEST_TOKEN, "0123456789abcdef" * 2
    digest = _node_eval(
        f"""
        const encoder = new TextEncoder();
        const key = await crypto.subtle.importKey("raw", encoder.encode({json.dumps(token)}),
          {{name: "HMAC", hash: "SHA-256"}}, false, ["sign"]);
        const signed = await crypto.subtle.sign("HMAC", key, encoder.encode({json.dumps(nonce)}));
        return [...new Uint8Array(signed)].map(byte => byte.toString(16).padStart(2, "0")).join("");
        """
    )
    assert digest == bridge_auth.sign(token, nonce)


@requires_node
def test_a_command_answers_only_the_socket_it_arrived_on() -> None:
    """A slow command must not spill its result into a replacement socket."""
    outcome = _node_worker_eval(
        f"""
        const token = {json.dumps(TEST_TOKEN)};
        await globalThis.__waitFor(() => globalThis.__fetchCalls() >= 1, "the first token read");
        await globalThis.__sleep(20);
        globalThis.__setToken('export const BRIDGE_TOKEN = "' + token + '";');

        await worker.connect();
        const first = globalThis.__sockets[0];
        first.onopen();
        await globalThis.__handshake(first, token);

        first.onmessage({{data: JSON.stringify({{type: "command", id: "fast", method: "tabs.list"}})}});
        await globalThis.__waitFor(() => first.sent.length > 2, "the answer to the fast command");

        let release = null;
        chrome.tabs.query = () => new Promise(resolve => {{ release = resolve; }});
        first.onmessage({{data: JSON.stringify({{type: "command", id: "slow", method: "tabs.list"}})}});
        await globalThis.__waitFor(() => release !== null, "the slow command to start");

        first.onclose({{code: 1006, reason: "dropped"}});
        await worker.connect();
        const second = globalThis.__sockets[1];
        second.onopen();
        release([]);
        await globalThis.__sleep(60);

        return {{
          fast: JSON.parse(first.sent[2]),
          first_after: first.sent.slice(3).map(item => JSON.parse(item)),
          second_frames: second.sent.map(item => JSON.parse(item).type),
        }};
        """
    )
    assert outcome["fast"] == {"type": "result", "id": "fast", "result": []}
    assert outcome["first_after"] == [], "the answer went to a socket that is already gone"
    # The replacement has only said hello; it has not been verified, so a result
    # landing there would be page data handed to an unproven peer.
    assert outcome["second_frames"] == ["hello"]


@requires_node
def test_the_token_is_re_read_after_it_was_missing() -> None:
    """A token written after the extension loaded must be picked up without a reload."""
    outcome = _node_worker_eval(
        f"""
        const token = {json.dumps(TEST_TOKEN)};
        let failure = null;
        try {{
          await worker.loadBridgeToken();
        }} catch (error) {{
          failure = String((error && error.message) || error);
        }}
        globalThis.__setToken('export const BRIDGE_TOKEN = "' + token + '";\\n');
        const recovered = await worker.loadBridgeToken();
        let junk = null;
        try {{
          worker.parseBridgeToken('export const BRIDGE_TOKEN = "nope";');
        }} catch (error) {{
          junk = String(error.message);
        }}
        return {{failure, recovered, junk}};
        """
    )
    assert outcome["failure"], "the first read should fail while the token file is absent"
    assert outcome["recovered"] == TEST_TOKEN
    assert "no usable token" in outcome["junk"]


@requires_node
def test_hello_carries_the_hash_of_the_code_this_worker_is_running() -> None:
    """Same version, different code must be visible in hello before auth."""
    import hashlib

    outcome = _node_worker_eval(
        _WORKER_READY
        + "await worker.connect();\n"
        "const socket = globalThis.__sockets[globalThis.__sockets.length - 1];\n"
        "socket.onopen();\n"
        "return JSON.parse(socket.sent[0]);",
    )
    assert outcome["type"] == "hello"
    token_source = f'export const BRIDGE_TOKEN = "{TEST_TOKEN}";'
    # The stub fetch serves that same body for every URL, and the hash covers
    # every module the worker runs (chrome_bootstrap.CODE_FILES), in order.
    from web_search_neo.chrome_bootstrap import CODE_FILES

    expected_hash = hashlib.sha256(token_source.encode("utf-8") * len(CODE_FILES)).hexdigest()
    assert outcome["browser"]["code_hash"] == expected_hash


# The bridge port is closed for most of the day and Chrome logs every refused
# attempt as a runtime error of the extension, so the schedule below is what
# keeps chrome://extensions from filling with identical lines. The tests that
# follow all start the same way: let the worker spend its own first attempt on
# the token that is not there yet, then hand it one, so what they measure is the
# schedule and not the load order.
_WORKER_READY = (
    'await globalThis.__waitFor(() => globalThis.__fetchCalls() >= 1, "the first token read");\n'
    "await globalThis.__sleep(20);\n"
    f"globalThis.__setToken('export const BRIDGE_TOKEN = \"{TEST_TOKEN}\";');\n"
)

# One attempt that finds nobody listening: the socket is built, never opens, and
# closes the way Chrome closes a refused connection.
_FAIL_ONCE = """
const failOnce = async () => {
  await worker.connect();
  const socket = globalThis.__sockets[globalThis.__sockets.length - 1];
  globalThis.__resetSchedule();
  socket.onclose({code: 1006, reason: ""});
  return {wait: globalThis.__scheduledWait(), via_alarm: globalThis.__alarms().length > 0};
};
"""


@requires_node
def test_popup_can_disable_reenable_and_release_the_companion() -> None:
    outcome = _node_worker_eval(
        """
        await globalThis.__sleep(30);
        const initially = await globalThis.__message({type: "companion.status"});
        let detaches = 0;
        chrome.debugger.detach = async () => { detaches += 1; };

        const enabling = await globalThis.__message({
          type: "companion.setEnabled", enabled: true,
        });
        await globalThis.__waitFor(() => globalThis.__sockets.length === 1, "enable to connect");
        const socket = globalThis.__sockets[0];
        socket.onopen();
        await globalThis.__handshake(socket, TOKEN);
        const connected = await globalThis.__message({type: "companion.status"});
        const disabled = await globalThis.__message({
          type: "companion.setEnabled", enabled: false,
        });
        return {
          initially, enabling, connected, disabled, detaches,
          stored: globalThis.__local().companion_enabled,
          socketState: socket.readyState,
        };
        """,
        prelude=(
            "globalThis.__seedLocal({companion_enabled: false});\n"
            "globalThis.__seedSession({bridge_state: {attachedTabs: [7]}});\n"
            f"globalThis.__setToken('export const BRIDGE_TOKEN = \"{TEST_TOKEN}\";');"
        ),
    )
    assert outcome["initially"]["enabled"] is False
    assert outcome["initially"]["connected"] is False
    assert outcome["enabling"]["enabled"] is True
    assert outcome["connected"]["connected"] is True
    assert outcome["disabled"]["enabled"] is False
    assert outcome["disabled"]["detached_tabs"] == 1
    assert outcome["detaches"] == 1
    assert outcome["stored"] is False
    assert outcome["socketState"] == 3


def test_popup_controls_have_unique_ids() -> None:
    popup = (PROJECT_ROOT / "chrome-extension" / "popup.html").read_text(encoding="utf-8")
    ids = re.findall(r'\bid="([^"]+)"', popup)
    assert len(ids) == len(set(ids))
    assert {"release-status", "release-tabs", "check-release", "open-github"} <= set(ids)
    assert {"port", "save-port", "reset-port", "next-attempt"} <= set(ids)
    # The session limit is a setting a user has to be able to find without
    # reading the server's environment; the popup is where the port already is.
    assert {
        "max-sessions", "save-max-sessions", "reset-max-sessions", "max-sessions-default",
    } <= set(ids)
    # The presence switch lives next to the master switch, not buried in Settings.
    assert {"presence"} <= set(ids)


@requires_node
def test_popup_checks_the_release_version_and_opens_github() -> None:
    popup_script = (PROJECT_ROOT / "chrome-extension" / "popup.js").as_uri()
    module = f"""
const callbacks = {{}};
const ids = [
  "enabled", "presence", "reconnect", "release-tabs", "status", "tabs", "bridge", "version",
  "release-status", "message", "check-release", "open-github", "update-companion",
  "update-hint",
  "port", "save-port", "reset-port", "port-default", "next-attempt",
  "max-sessions", "save-max-sessions", "reset-max-sessions", "max-sessions-default",
  "panel", "state-card", "max-sessions-value", "max-sessions-ceiling", "sessions-used",
  "meter-fill", "release-chip",
];
const nodes = new Map(ids.map(id => [id, {{
  textContent: "", title: "", value: "", dataset: {{}}, checked: false, disabled: false,
  hidden: false,
  style: {{width: ""}},
  addEventListener(type, callback) {{ callbacks[`${{id}}:${{type}}`] = callback; }},
}}]));
globalThis.document = {{
  querySelector: selector => nodes.get(selector.slice(1)),
  activeElement: null,
}};
const openedUrls = [];
const sent = [];
// The fake worker remembers what it was told, exactly as the real one does:
// a status read after a setting change has to report the setting, not the
// default, or the popup would appear to lose every change on its next refresh.
let heldPort = 8765;
let heldMaxSessions = 8;
let heldPresence = true;
globalThis.chrome = {{
  runtime: {{sendMessage: async message => {{
    sent.push(message);
    if (message.port !== undefined) heldPort = Number(message.port) || heldPort;
    if (message.max_sessions !== undefined) {{
      heldMaxSessions = Number(message.max_sessions) || heldMaxSessions;
    }}
    if (message.presence !== undefined) heldPresence = message.presence !== false;
    return {{
      enabled: true, connected: true, connecting: false, controlled_tabs: 2,
      bridge_url: `ws://127.0.0.1:${{heldPort}}`,
      bridge_port: heldPort,
      default_bridge_port: 8765,
      max_sessions: heldMaxSessions,
      default_max_sessions: 8,
      max_sessions_ceiling: 64,
      presence: heldPresence,
      version: "1.3.4",
    }};
  }}}},
  tabs: {{create: options => {{ openedUrls.push(options.url); }}}},
}};
// The check the popup runs on its own says this build is current; the tag is
// flipped only when Update is pressed, so the state the button acts on is the
// state under test and nothing else drifts with it.
let forcedTag = "v1.3.4";
globalThis.fetch = async () => ({{
  ok: true,
  json: async () => [{{
    tag_name: forcedTag,
    html_url: `https://github.com/NeoXider/web-search-neo/releases/tag/${{forcedTag}}`,
  }}],
}});
globalThis.setInterval = () => 0;
await import({json.dumps(popup_script)});
await new Promise(resolve => setTimeout(resolve, 20));
await callbacks["open-github:click"]();
await callbacks["check-release:click"]();
await new Promise(resolve => setTimeout(resolve, 20));
const firstCheck = {{
  release: nodes.get("release-status").textContent,
  state: nodes.get("release-status").dataset.state,
  chip: nodes.get("release-chip").dataset.state,
}};
nodes.get("port").value = "9001";
await callbacks["save-port:click"]();
await new Promise(resolve => setTimeout(resolve, 20));
nodes.get("max-sessions").value = "12";
await callbacks["save-max-sessions:click"]();
await new Promise(resolve => setTimeout(resolve, 20));
nodes.get("presence").checked = false;
await callbacks["presence:change"]();
await new Promise(resolve => setTimeout(resolve, 20));
// Update is pressed last: it re-checks GitHub, and this time a newer release is
// published, which is the state the button acts on.
forcedTag = "v999.0.0";
await callbacks["update-companion:click"]();
await new Promise(resolve => setTimeout(resolve, 40));
process.stdout.write(JSON.stringify({{
  release: firstCheck.release,
  releaseState: firstCheck.state,
  chipState: firstCheck.chip,
  opened: openedUrls,
  afterUpdateRelease: nodes.get("release-status").textContent,
  updateHint: nodes.get("update-hint").textContent,
  updateHintHidden: nodes.get("update-hint").hidden,
  updateMessage: nodes.get("message").textContent,
  updateMessages: sent.filter(item => item.type === "companion.reloadExtension"),
  tabs: nodes.get("tabs").textContent,
  version: nodes.get("version").textContent,
  panelState: nodes.get("panel").dataset.state,
  port: nodes.get("port").value,
  bridge: nodes.get("bridge").textContent,
  nextAttempt: nodes.get("next-attempt").textContent,
  portMessages: sent.filter(item => item.type === "companion.setBridgePort"),
  maxSessions: nodes.get("max-sessions").value,
  maxSessionsValue: nodes.get("max-sessions-value").textContent,
  sessionsUsed: nodes.get("sessions-used").textContent,
  meterFill: nodes.get("meter-fill").style.width,
  maxSessionsDefault: nodes.get("max-sessions-default").textContent,
  maxSessionsMessages: sent.filter(item => item.type === "companion.setMaxSessions"),
  presenceChecked: nodes.get("presence").checked,
  presenceMessages: sent.filter(item => item.type === "companion.setPresence"),
}}));
"""
    completed = subprocess.run(
        [NODE, "--input-type=module", "-e", module],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    outcome = json.loads(completed.stdout)
    assert outcome["release"] == "latest"
    assert outcome["releaseState"] == "current"
    assert outcome["chipState"] == "current"
    assert outcome["opened"][0] == "https://github.com/NeoXider/web-search-neo"
    # The widget renders only what the worker reported: two controlled tabs of
    # the eight-slot allowance, at this build's own version.
    assert outcome["tabs"] == "2"
    assert outcome["version"] == "1.3.4"
    assert outcome["panelState"] == "connected"
    # A connected companion has nothing to count down to; the subtext echoes
    # where the bridge is instead of inventing a retry.
    assert outcome["nextAttempt"] == "127.0.0.1:9001"
    # Applying a port asks the worker for it and re-renders from the answer,
    # rather than assuming the write succeeded.
    assert outcome["portMessages"] == [{"type": "companion.setBridgePort", "port": "9001"}]
    assert outcome["bridge"] == "127.0.0.1:9001"
    assert outcome["port"] == "9001"
    # The session cap is applied the same way the port is: asked of the worker,
    # then re-rendered from whatever the worker says it now holds.
    assert outcome["maxSessionsMessages"] == [
        {"type": "companion.setMaxSessions", "max_sessions": "12"}
    ]
    assert outcome["maxSessions"] == "12"
    assert outcome["maxSessionsDefault"] == "8"
    assert outcome["maxSessionsValue"] == "12"
    # The bar is the allowance in use: two tabs held of the twelve now allowed.
    assert outcome["sessionsUsed"] == "2"
    assert outcome["meterFill"] == "16.7%"
    # The presence switch is asked of the worker like the other settings, then
    # re-rendered from whatever the worker says it now holds.
    assert outcome["presenceMessages"] == [
        {"type": "companion.setPresence", "presence": False}
    ]
    assert outcome["presenceChecked"] is False
    # The Update button does the half it can do and names the half it cannot: it
    # re-checks the release, opens the page that explains what changed, prints the
    # pull-and-reinstall step it has no shell to run, and asks the worker to reload
    # the companion onto whatever is on disk now - which is the Reload nobody can
    # press from outside Chrome.
    assert outcome["afterUpdateRelease"] == "update v999.0.0"
    assert "git pull --ff-only" in outcome["updateHint"]
    assert "v999.0.0" in outcome["updateHint"]
    assert outcome["updateMessages"] == [{"type": "companion.reloadExtension"}]
    assert "v999.0.0" in outcome["updateMessage"]
    assert outcome["opened"][1].endswith("/releases/tag/v999.0.0")


@requires_node
def test_each_refused_connection_is_retried_later_than_the_last_up_to_a_minute() -> None:
    schedule = _node_worker_eval(
        """
        const rows = {};
        for (const kind of ["transport", "auth"]) {
          for (const streak of [0, 1, 2, 5, 40]) {
            const samples = [];
            for (let sample = 0; sample < 64; sample += 1) {
              samples.push(worker.backoffDelay(kind, streak));
            }
            rows[kind + ":" + streak] = {min: Math.min(...samples), max: Math.max(...samples)};
          }
        }
        return rows;
        """
    )
    floor = schedule["transport:0"]
    assert 1000 <= floor["min"] and floor["max"] <= 1500
    # A flat retry would repeat one number; jitter and growth both rule that out.
    assert floor["min"] < floor["max"], "the delay carries no jitter"
    for earlier, later in (
        ("transport:0", "transport:1"),
        ("transport:1", "transport:2"),
        ("transport:2", "transport:5"),
    ):
        assert schedule[later]["min"] > schedule[earlier]["max"], (earlier, later)
    capped = schedule["transport:40"]
    assert capped["max"] <= 60000 and capped["min"] >= 45000
    # A peer that answered and refused us is a slower problem than a closed port.
    assert schedule["auth:0"]["min"] >= floor["max"]
    assert schedule["auth:40"]["max"] <= 120000


@requires_node
def test_a_verified_handshake_puts_the_retry_back_on_its_floor() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY
        + _FAIL_ONCE
        + """
        const waits = [];
        for (let attempt = 0; attempt < 5; attempt += 1) waits.push((await failOnce()).wait);

        await worker.connect();
        const accepted = globalThis.__sockets[globalThis.__sockets.length - 1];
        accepted.onopen();
        await globalThis.__handshake(accepted, TOKEN);
        globalThis.__resetSchedule();
        accepted.onclose({code: 1006, reason: "server stopped"});

        return {waits, after_a_good_session: globalThis.__scheduledWait()};
        """
    )
    waits = outcome["waits"]
    assert waits[0] < 2000, "the first retry should still be prompt"
    assert waits == sorted(waits) and len(set(waits)) == len(waits), waits
    assert waits[-1] > 15000, "five refusals in a row should have slowed right down"
    assert outcome["after_a_good_session"] <= 1500, "a working session must clear the streak"


@requires_node
def test_a_refused_handshake_waits_on_its_own_slower_schedule() -> None:
    """A peer that answered and turned us away is not retried like a closed port."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + """
        await worker.connect();
        const answered = globalThis.__sockets[globalThis.__sockets.length - 1];
        answered.onopen();
        globalThis.__resetSchedule();
        answered.onclose({code: 1008, reason: "token mismatch"});
        const refused = globalThis.__scheduledWait();

        await worker.connect();
        const unanswered = globalThis.__sockets[globalThis.__sockets.length - 1];
        globalThis.__resetSchedule();
        unanswered.onclose({code: 1006, reason: ""});
        return {refused, closed_port: globalThis.__scheduledWait()};
        """
    )
    assert outcome["closed_port"] < 2000, "a closed port should be retried promptly"
    assert outcome["refused"] >= 7500 <= 120000
    assert outcome["refused"] > outcome["closed_port"] * 4
    # The two schedules are counted apart: a refusal must not slow down the
    # ordinary retry that follows it.
    assert outcome["closed_port"] <= 1500


@requires_node
def test_a_wait_the_worker_would_not_survive_is_handed_to_an_alarm() -> None:
    """MV3 suspends an idle worker, so only an alarm can bring it back."""
    steps = _node_worker_eval(
        _WORKER_READY
        + _FAIL_ONCE
        + """
        const steps = [];
        for (let attempt = 0; attempt < 8; attempt += 1) steps.push(await failOnce());
        return steps;
        """
    )
    assert [step["via_alarm"] for step in steps] == [step["wait"] >= 30000 for step in steps]
    assert any(step["via_alarm"] for step in steps), "no wait ever grew past the idle window"
    assert max(step["wait"] for step in steps) <= 60000


@requires_node
def test_a_periodic_heartbeat_alarm_is_armed_so_recovery_needs_no_click() -> None:
    """Without it, a socket that died while the worker slept waits for the icon."""
    outcome = _node_worker_eval(
        """
        await globalThis.__sleep(60);
        return globalThis.__alarms().filter(alarm => alarm.name === "bridge-heartbeat");
        """
    )
    assert outcome, "the worker armed no heartbeat alarm"
    assert outcome[-1]["periodInMinutes"] == 1


@requires_node
def test_the_heartbeat_re_arms_itself_and_yields_to_a_pending_attempt() -> None:
    """It must survive an evicted worker without stealing attempts from the backoff."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + """
        await worker.connect();
        const socket = globalThis.__sockets[globalThis.__sockets.length - 1];
        socket.onclose({code: 1006, reason: ""});
        const before = globalThis.__sockets.length;
        globalThis.__fire("alarm", {name: "bridge-heartbeat"});
        await globalThis.__sleep(60);
        const beats = globalThis.__alarms().filter(alarm => alarm.name === "bridge-heartbeat");
        return {before, after: globalThis.__sockets.length, beats: beats.length};
        """
    )
    # The wait the close handler just scheduled is the one that should run, so a
    # heartbeat landing inside it changes nothing but its own next firing.
    assert outcome["after"] == outcome["before"], "the heartbeat spent an attempt the backoff owned"
    assert outcome["beats"] >= 2, "the heartbeat did not re-arm after firing"


@requires_node
def test_without_the_alarms_permission_no_wait_outlives_the_idle_worker() -> None:
    """A timer Chrome would kill mid-wait leaves the bridge offline for good."""
    steps = _node_worker_eval(
        _WORKER_READY
        + _FAIL_ONCE
        + """
        const steps = [];
        for (let attempt = 0; attempt < 8; attempt += 1) steps.push(await failOnce());
        return {steps, alarms: globalThis.__alarms()};
        """,
        prelude="delete globalThis.chrome.alarms;",
    )
    waits = [step["wait"] for step in steps["steps"]]
    assert steps["alarms"] == []
    assert max(waits) <= 25000
    assert waits[1] > waits[0], "the backoff should still grow up to the ceiling"


@requires_node
@pytest.mark.parametrize("peer_reply", [False, True])
def test_heartbeat_recovers_a_silent_open_socket(peer_reply: bool) -> None:
    outcome = _node_worker_eval(
        _WORKER_READY
        + """
        await worker.connect();
        const peer = globalThis.__sockets.at(-1);
        peer.onopen();
        await globalThis.__handshake(peer, TOKEN);
        const later = Date.now() + 120000;
        Date.now = () => later;
        if (PEER_REPLY) peer.onmessage({data: JSON.stringify({type: "pong"})});

        globalThis.__fire("alarm", {name: "bridge-heartbeat"});
        if (!PEER_REPLY) {
          await globalThis.__waitFor(() => globalThis.__sockets.length === 2, "automatic reconnect");
          const replacement = globalThis.__sockets.at(-1);
          replacement.onopen();
          await globalThis.__handshake(replacement, TOKEN);
        }
        const state = await globalThis.__message({type: "companion.status"});
        return {closed: peer.readyState === WebSocket.CLOSED, connected: state.connected,
          sockets: globalThis.__sockets.length};
        """,
        prelude=f"const PEER_REPLY = {json.dumps(peer_reply)};",
    )
    assert outcome == {"closed": not peer_reply, "connected": True, "sockets": 1 if peer_reply else 2}


@requires_node
def test_a_restarted_worker_resumes_the_stored_wait_instead_of_attempting_at_once() -> None:
    """Any event that wakes an evicted worker would otherwise spend an attempt."""
    outcome = _node_worker_eval(
        """
        await globalThis.__sleep(60);
        return {
          attempts: globalThis.__fetchCalls(),
          sockets: globalThis.__sockets.length,
          wait: globalThis.__scheduledWait(),
        };
        """,
        prelude=(
            "globalThis.__seedSession({bridge_backoff: "
            "{transport: 6, auth: 0, nextAttemptAt: Date.now() + 45000}});"
        ),
    )
    assert outcome["attempts"] == 0 and outcome["sockets"] == 0
    assert 30000 <= outcome["wait"] <= 46000


@requires_node
def test_the_panel_open_retries_at_once_but_two_opens_are_not_two_attempts() -> None:
    """Opening the panel is how a user says the server is up; it must not become a loop.

    The toolbar click itself belongs to the manifest popup (no action.onClicked
    listener may swallow it), so the retry-now signal is companion.connectNow,
    sent by the popup on boot.
    """
    outcome = _node_worker_eval(
        _WORKER_READY
        + """
        await globalThis.__sleep(1600);
        globalThis.__resetSchedule();
        await globalThis.__message({type: "companion.connectNow"});
        await globalThis.__waitFor(() => globalThis.__sockets.length >= 1, "the socket the panel open asked for");
        const after_one = globalThis.__sockets.length;
        await globalThis.__message({type: "companion.connectNow"});
        const wait = globalThis.__scheduledWait();
        globalThis.__fire("clicked");
        await globalThis.__sleep(50);
        return {after_one, after_two: globalThis.__sockets.length, wait};
        """
    )
    assert outcome["after_one"] == 1, "opening the panel should connect straight away"
    assert outcome["after_two"] == 1, "a second open inside the floor must not attempt again (nor may a clicked event)"
    assert 0 < outcome["wait"] <= 1500


@requires_node
def test_the_reload_command_answers_before_it_takes_the_worker_down() -> None:
    """Reloading is the only way to update the companion without a manual click."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + """
        await worker.connect();
        const socket = globalThis.__sockets[globalThis.__sockets.length - 1];
        socket.onopen();
        await globalThis.__handshake(socket, TOKEN);
        // A wait left over from an earlier outage; the worker that comes back
        // would otherwise honour it instead of connecting.
        globalThis.__seedSession({bridge_backoff: {transport: 9, auth: 9, nextAttemptAt: Date.now() + 60000}});

        socket.onmessage({data: JSON.stringify({
          type: "command", id: "reload-1", method: "runtime.reload",
        })});
        await globalThis.__waitFor(() => socket.sent.length > 2, "the answer to the reload request");
        const answer = JSON.parse(socket.sent[2]);
        const before = globalThis.__reloads();
        const stored = globalThis.__session().bridge_backoff;
        await globalThis.__sleep(500);
        return {answer, before, after: globalThis.__reloads(), stored};
        """
    )
    assert outcome["answer"]["id"] == "reload-1"
    assert outcome["answer"]["result"]["reloading"] is True
    assert outcome["answer"]["result"]["version"] == "0.0.0-test"
    assert outcome["answer"]["result"]["extension_id"] == "stub-extension-id"
    assert outcome["before"] == 0, "the worker went down before the caller was answered"
    assert outcome["after"] == 1, "the reload never happened"
    assert outcome["stored"] == {"transport": 0, "auth": 0, "nextAttemptAt": 0}


# A worker restart and a browser restart look almost the same from inside the
# extension - the module starts over either way - and the run id has to tell them
# apart, so both are spelled out here rather than argued about. Importing the
# module again under a different query string is a real second module instance
# with its own module scope, which is exactly what Chrome hands a worker it
# evicted; what carries over is the session store, exactly as in a browser that
# never closed.
_WORKER_RESTART = (
    "const restarted = await import("
    + json.dumps(SERVICE_WORKER_MODULE + "?worker-restart=1")
    + ");\n"
)
# Chrome empties chrome.storage.session when the browser shuts down. Nothing else
# about a browser restart is visible to the extension, so this is what one is.
_BROWSER_RESTART = (
    "const store = globalThis.__session();\n"
    "for (const key of Object.keys(store)) delete store[key];\n"
    "const restarted = await import("
    + json.dumps(SERVICE_WORKER_MODULE + "?browser-restart=1")
    + ");\n"
)
# A module that has just started is already connecting on its own, so this waits
# for a socket that did not exist before rather than taking the newest one: taking
# the newest one reads the hello of whichever instance got there first, which is
# how the first draft of these tests managed to pass while proving nothing.
_HELLO_ONCE = """
const helloFrom = async instance => {
  const before = globalThis.__sockets.length;
  await instance.connect();
  await globalThis.__waitFor(
    () => globalThis.__sockets.length > before, "a socket from this instance");
  const socket = globalThis.__sockets[globalThis.__sockets.length - 1];
  socket.onopen();
  return JSON.parse(socket.sent[socket.sent.length - 1]);
};
"""


@requires_node
def test_the_browser_run_id_holds_across_a_worker_restart() -> None:
    """MV3 evicts the worker constantly; an id that changed with it would be noise."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _HELLO_ONCE
        + """
        const first = await helloFrom(worker);
        """
        + _WORKER_RESTART
        + """
        const second = await helloFrom(restarted);
        return {
          first: first.browser,
          second: second.browser,
          stored: globalThis.__session().browser_run,
        };
        """
    )
    run = outcome["first"]["browser_run"]
    assert isinstance(run, str) and len(run) == 32 and int(run, 16) >= 0
    assert outcome["second"]["browser_run"] == run, "an evicted worker is not a new browser"
    assert outcome["stored"] == run
    assert outcome["first"]["name"] == "Chrome"


@requires_node
def test_the_browser_run_id_changes_when_the_browser_restarts() -> None:
    """The whole point: the id is what says the tab ids started over."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _HELLO_ONCE
        + """
        const first = await helloFrom(worker);
        """
        + _BROWSER_RESTART
        + """
        const second = await helloFrom(restarted);
        return {first: first.browser.browser_run, second: second.browser.browser_run};
        """
    )
    assert outcome["first"] and outcome["second"]
    assert outcome["first"] != outcome["second"]


@requires_node
def test_a_browser_start_replaces_an_id_that_outlived_its_browser() -> None:
    """If the session store was not emptied, onStartup is what still catches it."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _HELLO_ONCE
        + """
        const first = await helloFrom(worker);
        const socket = globalThis.__sockets[globalThis.__sockets.length - 1];
        globalThis.__fire("startup");
        await globalThis.__waitFor(
          () => globalThis.__session().browser_run !== first.browser.browser_run,
          "the browser start to mint a new run id",
        );
        const closed = socket.readyState === 3;
        const second = await helloFrom(worker);
        return {first: first.browser.browser_run, second: second.browser.browser_run, closed};
        """,
        prelude='globalThis.__seedSession({browser_run: "0123456789abcdef0123456789abcdef"});',
    )
    assert outcome["first"] == "0123456789abcdef0123456789abcdef"
    assert outcome["second"] != outcome["first"], "a browser start must not inherit an id"
    assert outcome["closed"], "the daemon still holds the stale id until we say hello again"


@requires_node
def test_a_browser_start_keeps_the_id_this_worker_just_minted() -> None:
    """Re-minting here would invalidate healthy sessions - the same bug, mirrored."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _HELLO_ONCE
        + """
        const first = await helloFrom(worker);
        const socket = globalThis.__sockets[globalThis.__sockets.length - 1];
        globalThis.__fire("startup");
        await globalThis.__sleep(120);
        return {
          first: first.browser.browser_run,
          stored: globalThis.__session().browser_run,
          open: socket.readyState === 1,
        };
        """
    )
    assert outcome["stored"] == outcome["first"]
    assert outcome["open"], "the live connection was dropped over an id that never changed"


def test_the_run_id_reaches_a_client_when_the_browser_arrives() -> None:
    """The fresh-connect path: a client that was already waiting is pushed the state."""
    with _running_daemon() as daemon:
        with _attached_client(daemon) as client:
            assert client.browser_info == {}
            companion = _FakeCompanion(daemon.port, run="run-of-the-first-browser")
            try:
                assert client.wait_connected(2.0)
                assert client.browser_info["browser_run"] == "run-of-the-first-browser"
                assert client.browser_run == "run-of-the-first-browser"
                assert client.status()["browser"]["browser_run"] == "run-of-the-first-browser"
                assert daemon.browser_info["browser_run"] == "run-of-the-first-browser"
            finally:
                companion.close()


def test_the_code_hash_reaches_a_client_when_the_browser_arrives() -> None:
    """Stale-code detection lives on the daemon side of this field."""
    with _running_daemon() as daemon:
        with _attached_client(daemon) as client:
            companion = _FakeCompanion(
                daemon.port, run="run-of-the-third-browser", code_hash="ab" * 32
            )
            try:
                assert client.wait_connected(2.0)
                assert client.status()["browser"]["code_hash"] == "ab" * 32
                assert daemon.browser_info["code_hash"] == "ab" * 32
            finally:
                companion.close()


def test_a_client_attaching_to_a_linked_daemon_learns_the_run_id() -> None:
    """The daemon outlives every client, so this is the common path, not the rare one."""
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port, run="run-of-the-second-browser")
        try:
            # No client was listening when the companion said hello, so nothing was
            # pushed; the status call the client makes on connect is all it gets.
            with _attached_client(daemon) as client:
                assert client.wait_connected(2.0)
                assert client.browser_run == "run-of-the-second-browser"
        finally:
            companion.close()


def test_a_restarted_browser_reaches_a_client_that_never_disconnected() -> None:
    """The defect end to end: the daemon stays up across the restart, so it must tell."""
    with _running_daemon() as daemon:
        first = _FakeCompanion(daemon.port, run="before-the-restart")
        try:
            with _attached_client(daemon) as client:
                assert client.wait_connected(2.0)
                assert client.browser_run == "before-the-restart"
                # Chrome closed and opened again; the companion of the new run
                # dials the same daemon and takes the connection over.
                second = _FakeCompanion(daemon.port, nonce="1a" * 16, run="after-the-restart")
                try:
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline:
                        if client.browser_run == "after-the-restart":
                            break
                        time.sleep(0.05)
                    assert client.browser_run == "after-the-restart", (
                        "a client holding tab ids from the old run was never told"
                    )
                finally:
                    second.close()
        finally:
            first.close()


def test_two_agents_cannot_drive_the_same_tab() -> None:
    """The guard used to live in one process's globals, which two processes ignore."""
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port, run="one-browser")
        try:
            with _attached_client(daemon) as first, _attached_client(daemon) as second:
                assert first.wait_connected(2.0) and second.wait_connected(2.0)
                granted = first.claim_tab(41)
                assert granted["status"] == "granted" and granted["granted"] is True
                assert granted["browser_run"] == "one-browser"

                refused = second.claim_tab(41)
                assert refused["status"] == "refused" and refused["granted"] is False
                # The message is shown to a person, so it has to name the holder
                # rather than only saying no.
                assert "41" in refused["reason"] and "another agent" in refused["reason"]
                assert refused["holder"]["label"] == daemon.claimed_tabs[41]
                assert refused["holder"]["held_seconds"] >= 0

                # A different tab is nobody's business but the asker's.
                assert second.claim_tab(42)["granted"] is True
                # And renewing your own grip is not a conflict with yourself.
                assert first.claim_tab(41)["granted"] is True

                assert first.release_tab(41) == {"released": True, "tab_id": 41, "reason": None}
                assert second.claim_tab(41)["granted"] is True
                # Releasing what is now someone else's must not take it from them.
                assert first.release_tab(41)["released"] is False
                assert 41 in daemon.claimed_tabs, "the tab lost its owner"
        finally:
            companion.close()


def _next_frame(websocket, wanted: str, timeout: float = 5.0) -> dict:
    """The next frame of one type, skipping state the daemon pushes unasked.

    A raw socket is not the real client: it has no dispatcher, so an ``extension``
    state frame arriving between a question and its answer looks like the answer.
    """
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"no {wanted} frame arrived")
        frame = json.loads(websocket.recv(timeout=remaining))
        if frame.get("type") == wanted:
            return frame


def _settle(check, label: str, seconds: float = 5.0) -> None:
    """Wait for state the daemon *pushes* rather than answers, and name the wait."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {label}")


def test_each_client_can_see_the_other_agents_and_the_tabs_they_hold() -> None:
    """A co-tenant used to be invisible until a claim of ours came back refused.

    Which is too late to be useful: by then the agent has already picked a tab,
    and the list it picked from - the only list there is - said nothing about
    that tab being driven. The register lives in the daemon and nowhere else, so
    unless the daemon says who holds what, no client can know.
    """
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port, run="one-browser")
        try:
            with _attached_client(daemon) as first, _attached_client(daemon) as second:
                assert first.wait_connected(2.0) and second.wait_connected(2.0)
                _settle(
                    lambda: first.status(0.0)["daemon"]["clients"] == 2,
                    "the second agent to be counted",
                )

                assert first.claim_tab(41)["granted"] is True
                _settle(
                    lambda: second.status(0.0)["daemon"]["claims"],
                    "the claim to reach the other agent",
                )

                theirs = second.status(0.0)["daemon"]
                assert [claim["tab_id"] for claim in theirs["claims"]] == [41]
                assert theirs["claims"][0]["mine"] is False
                # Named, not anonymous: "somebody has it" invites retrying forever.
                assert theirs["claims"][0]["holder"] == daemon.claimed_tabs[41]
                # An instant travels, a duration does not: the claim list is
                # pushed once and read many times, so the age is computed on
                # every read rather than measured when it was sent.
                assert theirs["claims"][0]["since"] > 0
                first_age = theirs["claims"][0]["held_seconds"]
                assert first_age >= 0
                time.sleep(1.1)
                assert second.status(0.0)["daemon"]["claims"][0]["held_seconds"] > first_age

                assert first.status(0.0)["daemon"]["claims"][0]["mine"] is True

                # And letting go has to reach them too, or the tab reads as taken
                # for as long as nothing else makes the daemon speak.
                assert first.release_tab(41)["released"] is True
                _settle(
                    lambda: not second.status(0.0)["daemon"]["claims"],
                    "the release to reach the other agent",
                )
        finally:
            companion.close()


def test_a_departing_agent_stops_being_counted_by_the_one_that_stays() -> None:
    """Otherwise the browser reads as crowded long after everyone else has left."""
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port, run="one-browser")
        try:
            with _attached_client(daemon) as survivor:
                assert survivor.wait_connected(2.0)
                with _attached_client(daemon) as leaving:
                    assert leaving.wait_connected(2.0)
                    assert leaving.claim_tab(41)["granted"] is True
                    _settle(
                        lambda: survivor.status(0.0)["daemon"]["clients"] == 2,
                        "the second agent to be counted",
                    )
                    _settle(
                        lambda: survivor.status(0.0)["daemon"]["claims"],
                        "the other agent's claim to arrive",
                    )
                _settle(
                    lambda: survivor.status(0.0)["daemon"]["clients"] == 1,
                    "the departure to be noticed",
                )
                assert survivor.status(0.0)["daemon"]["claims"] == []
        finally:
            companion.close()


def test_retiring_a_daemon_waits_for_its_own_answer_not_the_next_frame() -> None:
    """The daemon pushes state whenever the crowd or the claims change.

    So the frame arriving after a control question is not reliably the answer to
    it. Taking it for one returned from the stop request before the daemon had
    begun to stop, and the dial that immediately follows then landed on a
    listener already refusing connections - surfacing as an unexplained
    ``HTTP 503`` in place of the version conflict this path exists to resolve.
    """

    class _Connection:
        def __init__(self) -> None:
            self.sent: list[dict] = []
            self.frames: list[str] = []
            self.closed: tuple | None = None

        def send(self, payload: str) -> None:
            message = json.loads(payload)
            self.sent.append(message)
            self.frames = [
                # Pushed state first, exactly as a real daemon may do.
                json.dumps({"type": "extension", "connected": True, "clients": 2}),
                json.dumps(
                    {
                        "type": "control_result",
                        "id": message["id"],
                        "result": {"stopping": True},
                    }
                ),
            ]

        def recv(self, timeout: float | None = None) -> str:
            assert self.frames, "read past the answer it was waiting for"
            return self.frames.pop(0)

        def close(self, code: int | None = None, reason: str | None = None) -> None:
            self.closed = (code, reason)

    connection = _Connection()
    client = ChromeBridge(port=_free_port(), token=TEST_TOKEN, spawn=False)
    try:
        client._retire(connection, "9.9.9")
    finally:
        client.shutdown()

    assert connection.sent[0]["method"] == "shutdown"
    assert connection.frames == [], "the pushed state was mistaken for the answer"
    assert connection.closed is not None and connection.closed[0] == 1000


def test_a_client_still_completes_its_handshake_while_the_bridge_is_busy() -> None:
    """Its acknowledgement must reach it before any state push can.

    A client is not listening for pushed state until it has read the ack, so a
    broadcast that got there first would be read as the ack and the handshake
    would fail with "not a bridge daemon". Every attach and detach now makes the
    daemon broadcast, so this is a race that runs on every connection rather than
    a theoretical one.
    """
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port, run="one-browser")
        try:
            with _attached_client(daemon) as resident:
                assert resident.wait_connected(2.0)
                assert resident.claim_tab(41)["granted"] is True
                for _ in range(5):
                    with _attached_client(daemon) as visitor:
                        # Connected at all means the hello_ack was read as one.
                        assert visitor.wait_connected(3.0), "a handshake lost its ack"
                        assert visitor.status(0.0)["daemon"]["linked"] is True
                # The resident kept its tab through all that coming and going.
                assert resident.claimed_tabs == (41,)
        finally:
            companion.close()


def test_the_tab_list_marks_a_tab_another_agent_is_already_driving(monkeypatch) -> None:
    """Choosing a tab is done from this list, so this list is where the mark belongs."""

    class _Stub:
        def status(self, _wait_seconds):
            return {
                "connected": True,
                "daemon": {
                    "clients": 2,
                    "claims": [
                        {
                            "tab_id": 7,
                            "holder": "python#900",
                            "since": time.time() - 12.0,
                            "held_seconds": 12.0,
                            "mine": False,
                        },
                        {
                            "tab_id": 9,
                            "holder": "python#100",
                            "since": time.time() - 1.0,
                            "held_seconds": 1.0,
                            "mine": True,
                        },
                    ],
                },
            }

        def request(self, method, params=None, timeout=0.0):
            assert method == "tabs.list"
            return [{"id": 7, "url": "a"}, {"id": 8, "url": "b"}, {"id": 9, "url": "c"}]

    monkeypatch.setattr(chrome_bridge, "get_chrome_bridge", lambda: _Stub())
    tabs = {tab["id"]: tab for tab in chrome_bridge.list_current_chrome_tabs(0.0)["tabs"]}
    assert tabs[7]["driven_by"] == "python#900" and tabs[7]["driven_by_me"] is False
    assert tabs[7]["driven_for_seconds"] == 12.0
    assert tabs[9]["driven_by_me"] is True
    # A free tab that looked taken would be as unhelpful as a taken one that did not.
    assert "driven_by" not in tabs[8]


def test_a_tab_claim_dies_with_the_client_that_made_it() -> None:
    """A claim nobody can release would take the tab out of use until a restart."""
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port, run="one-browser")
        try:
            # A raw socket, so the drop is abrupt: no release, no goodbye, exactly
            # what an MCP server that is killed mid-session leaves behind.
            doomed = connect(f"ws://127.0.0.1:{daemon.port}")
            assert _handshake(doomed, nonce="2b" * 16, role="client")["type"] == "hello_ack"
            doomed.send(
                json.dumps({"type": "control", "id": "c1", "method": "claim_tab", "tab_id": 41})
            )
            # Read past the pushed state: the daemon tells every client when the
            # crowd or the claims change, so an answer is not always the next
            # frame on the wire. The real client's dispatcher does the same.
            assert _next_frame(doomed, "control_result")["result"]["granted"] is True
            assert 41 in daemon.claimed_tabs

            doomed.close()
            deadline = time.monotonic() + 5.0
            while daemon.claimed_tabs and time.monotonic() < deadline:
                time.sleep(0.05)
            assert daemon.claimed_tabs == {}, "the tab is stranded until the daemon restarts"

            with _attached_client(daemon) as survivor:
                assert survivor.wait_connected(2.0)
                assert survivor.claim_tab(41)["granted"] is True
        finally:
            companion.close()


def test_claims_are_dropped_when_the_browser_behind_them_changes() -> None:
    """Tab 41 of the new browser has nothing to do with tab 41 of the old one."""
    with _running_daemon() as daemon:
        first_browser = _FakeCompanion(daemon.port, run="before-the-restart")
        try:
            with _attached_client(daemon) as client:
                assert client.wait_connected(2.0)
                assert client.claim_tab(41)["granted"] is True
                assert 41 in daemon.claimed_tabs

                second_browser = _FakeCompanion(
                    daemon.port, nonce="3c" * 16, run="after-the-restart"
                )
                try:
                    deadline = time.monotonic() + 5.0
                    while daemon.claimed_tabs and time.monotonic() < deadline:
                        time.sleep(0.05)
                    assert daemon.claimed_tabs == {}
                    with _attached_client(daemon) as newcomer:
                        assert newcomer.wait_connected(2.0)
                        fresh = newcomer.claim_tab(41)
                        assert fresh["granted"] is True
                        assert fresh["browser_run"] == "after-the-restart"
                finally:
                    second_browser.close()
        finally:
            first_browser.close()


def test_a_companion_reconnecting_does_not_cost_anyone_their_tab() -> None:
    """Only a different browser invalidates a claim; a dropped socket does not."""
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port, run="one-browser")
        with _attached_client(daemon) as client:
            assert client.wait_connected(2.0)
            assert client.claim_tab(41)["granted"] is True
            companion.close()
            deadline = time.monotonic() + 5.0
            while daemon.connected and time.monotonic() < deadline:
                time.sleep(0.05)
            again = _FakeCompanion(daemon.port, nonce="4d" * 16, run="one-browser")
            try:
                assert client.wait_connected(2.0)
                assert set(daemon.claimed_tabs) == {41}
                with _attached_client(daemon) as other:
                    assert other.wait_connected(2.0)
                    assert other.claim_tab(41)["granted"] is False
            finally:
                again.close()


def _settled(check, label: str, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {label}")


def test_a_client_asks_for_its_tabs_again_on_a_link_it_had_to_rebuild() -> None:
    """A claim belongs to a connection, and connections do not last.

    Dropping the link and letting it form again is what a daemon restart looks
    like from this side, and a daemon restart is precisely when another agent is
    starting up too - so a guard that quietly forgot itself here would be missing
    at the one moment it is needed.
    """
    port = _free_port()
    client = ChromeBridge(port=port, token=TEST_TOKEN, spawn=False)
    try:
        with _running_daemon(port=port) as daemon:
            client.start()
            assert client.claim_tab(41)["granted"] is True
            assert client.claimed_tabs == (41,)

            client.shutdown()
            _settled(lambda: daemon.claimed_tabs == {}, "the daemon to free the orphaned tab")

            client.start()
            _settled(lambda: set(daemon.claimed_tabs) == {41}, "the client to ask again")
            assert client.claimed_tabs == (41,)
            with _attached_client(daemon) as newcomer:
                assert newcomer.claim_tab(41)["granted"] is False
    finally:
        client.shutdown()


def test_a_tab_lost_while_the_link_was_down_stops_being_ours() -> None:
    """Telling a caller it still owns a tab that it does not is the worse failure."""
    port = _free_port()
    client = ChromeBridge(port=port, token=TEST_TOKEN, spawn=False)
    try:
        with _running_daemon(port=port) as daemon:
            client.start()
            assert client.claim_tab(41)["granted"] is True
            client.shutdown()
            _settled(lambda: daemon.claimed_tabs == {}, "the daemon to free the orphaned tab")

            with _attached_client(daemon) as squatter:
                # Somebody else got there first while the link was down.
                assert squatter.claim_tab(41)["granted"] is True
                client.start()
                _settled(lambda: client.claimed_tabs == (), "the client to give the tab up")
                # And the tab stayed with whoever actually holds it.
                assert 41 in daemon.claimed_tabs
                assert squatter.claimed_tabs == (41,)
    finally:
        client.shutdown()


def test_a_claim_survives_the_daemon_learning_which_browser_it_serves() -> None:
    """A daemon starts knowing no run at all, and that is not a browser change.

    Anything claimed before the companion said hello was claimed against the
    browser that is about to say hello - there is only one - so learning its name
    must adopt those claims, not throw them away behind the holder's back.
    """
    with _running_daemon() as daemon:
        with _attached_client(daemon) as holder:
            assert holder.claim_tab(41)["granted"] is True
            companion = _FakeCompanion(daemon.port, run="run-X")
            try:
                _settled(lambda: holder.browser_run == "run-X", "the client to see the browser")
                assert set(daemon.claimed_tabs) == {41}, "the claim was thrown away"
                assert holder.claimed_tabs == (41,)
                with _attached_client(daemon) as newcomer:
                    assert newcomer.claim_tab(41)["granted"] is False
            finally:
                companion.close()


def test_a_re_asserted_claim_survives_the_companion_coming_back() -> None:
    """The whole sequence: daemon replaced, client re-claims, companion returns."""
    port = _free_port()
    client = ChromeBridge(port=port, token=TEST_TOKEN, spawn=False)
    try:
        with _running_daemon(port=port) as first_daemon:
            companion = _FakeCompanion(first_daemon.port, run="run-X")
            client.start()
            assert client.claim_tab(41)["browser_run"] == "run-X"
            companion.close()
        # The daemon is replaced - the version handshake does exactly this on an
        # upgrade - and the client, which reconnects in well under a second, gets
        # there long before the companion is out of its own backoff.
        with _running_daemon(port=port) as second_daemon:
            _settled(lambda: set(second_daemon.claimed_tabs) == {41}, "the client to re-claim")
            returning = _FakeCompanion(second_daemon.port, nonce="5e" * 16, run="run-X")
            try:
                _settled(lambda: client.browser_run == "run-X", "the state push")
                assert set(second_daemon.claimed_tabs) == {41}, "the re-asserted claim was lost"
                assert client.claimed_tabs == (41,)
                with _attached_client(second_daemon) as newcomer:
                    assert newcomer.claim_tab(41)["granted"] is False
            finally:
                returning.close()
    finally:
        client.shutdown()


def test_a_re_asserted_claim_still_goes_when_the_browser_really_changed() -> None:
    """The other half: adopting the unknown must not adopt the genuinely stale."""
    port = _free_port()
    client = ChromeBridge(port=port, token=TEST_TOKEN, spawn=False)
    try:
        with _running_daemon(port=port) as first_daemon:
            companion = _FakeCompanion(first_daemon.port, run="run-X")
            client.start()
            assert client.claim_tab(41)["browser_run"] == "run-X"
            companion.close()
        with _running_daemon(port=port) as second_daemon:
            _settled(lambda: set(second_daemon.claimed_tabs) == {41}, "the client to re-claim")
            # A different browser this time: tab 41 is somebody else's tab now.
            other_browser = _FakeCompanion(second_daemon.port, nonce="6f" * 16, run="run-Y")
            try:
                _settled(lambda: second_daemon.claimed_tabs == {}, "the stale claim to go")
                _settled(lambda: client.claimed_tabs == (), "the client to stop believing")
                with _attached_client(second_daemon) as newcomer:
                    assert newcomer.claim_tab(41)["granted"] is True
            finally:
                other_browser.close()
    finally:
        client.shutdown()


def test_a_claim_made_against_a_browser_that_is_gone_is_refused() -> None:
    """A re-assert naming a run the daemon knows is over cannot be honoured."""
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port, run="run-now")
        try:
            with _attached_client(daemon) as client:
                _settled(lambda: client.browser_run == "run-now", "the browser state")
                answer = client._control("claim_tab", {"tab_id": 41, "browser_run": "run-before"})
                assert answer["granted"] is False
                assert "different browser" in answer["reason"]
                assert daemon.claimed_tabs == {}
        finally:
            companion.close()


def test_a_peer_that_accepts_and_then_says_nothing_is_hung_up_on() -> None:
    """An abandoned socket keeps a reader thread, and the retry dials another.

    The trigger is narrow - something is listening on the port and will not talk,
    a wedged daemon or a foreign server - but the server that meets it runs for
    days, and every attempt would leave one more socket behind it.
    """

    class _SilentPeer:
        def __init__(self, on_send: Exception | None = None) -> None:
            self.closed: list[int] = []
            self.on_send = on_send

        def send(self, text: str) -> None:
            if self.on_send is not None:
                raise self.on_send

        def recv(self, timeout: float | None = None):
            raise TimeoutError("timed out waiting for the hello_ack")

        def close(self, code: int = 1000, reason: str = "") -> None:
            self.closed.append(code)

    client = ChromeBridge(port=_free_port(), token=TEST_TOKEN, spawn=False, start_timeout=0.1)
    try:
        for peer in (_SilentPeer(), _SilentPeer(on_send=OSError("broken pipe"))):
            with pytest.raises(ChromeBridgeError):
                client._handshake(peer)
            assert peer.closed, "the socket was left open for the garbage collector"
    finally:
        client.shutdown()


def test_a_claim_with_nobody_to_ask_is_not_a_refusal() -> None:
    """'Nobody answered' and 'someone else has it' must not look the same."""
    lonely = ChromeBridge(port=_free_port(), token=TEST_TOKEN, spawn=False, start_timeout=0.2)
    try:
        answer = lonely.claim_tab(41)
        assert answer["status"] == "unavailable"
        assert answer["granted"] is False
        assert "could not be asked" in answer["reason"]
        assert lonely.release_tab(41)["released"] is False
    finally:
        lonely.shutdown()


def test_a_daemon_that_never_heard_of_claims_reads_as_unavailable() -> None:
    """An older daemon answers with an error, which is not a "no" either."""

    class _DaemonWithoutClaims(BridgeDaemon):
        def _answer_control(self, client, message) -> None:
            if message.get("method") in {"claim_tab", "release_tab"}:
                client.send_quietly(
                    {
                        "type": "control_result",
                        "id": message.get("id"),
                        "error": f"Unknown bridge control method {message.get('method')!r}",
                    }
                )
                return
            super()._answer_control(client, message)

    daemon = _DaemonWithoutClaims(port=_free_port(), token=TEST_TOKEN)
    daemon.start()
    assert daemon.startup_error is None, daemon.startup_error
    try:
        with _attached_client(daemon) as client:
            answer = client.claim_tab(41)
            assert answer["status"] == "unavailable" and answer["granted"] is False
            assert "Unknown bridge control method" in answer["reason"]
    finally:
        daemon.shutdown()


def test_a_tab_id_that_is_not_a_number_is_refused_rather_than_stored() -> None:
    with _running_daemon() as daemon:
        with _attached_client(daemon) as client:
            answer = client._control("claim_tab", {"tab_id": None})
            assert answer["granted"] is False and "numeric" in answer["reason"]
            assert daemon.claimed_tabs == {}


def test_a_companion_too_old_to_mint_a_run_id_is_still_served() -> None:
    """Requiring the id would take the browser away from anyone mid-update."""
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port)
        try:
            with _attached_client(daemon) as client:
                assert client.wait_connected(2.0)
                # Present and empty, not missing: a caller reading it never has to
                # tell "the companion said nothing" from "the daemon dropped it".
                assert client.browser_info["browser_run"] is None
                assert client.browser_run is None
                answers: list = []
                caller = threading.Thread(
                    target=lambda: answers.append(client.request("tabs.list", timeout=10.0))
                )
                caller.start()
                command = companion.take_command()
                companion.answer(command, [])
                caller.join(timeout=5.0)
                assert answers == [[]], "an old companion must still be able to work"
        finally:
            companion.close()


@pytest.mark.parametrize("junk", [17, "", {"id": "x"}, ["x"], "x" * 257])
def test_a_run_id_that_is_not_an_identity_is_reported_as_none(junk) -> None:
    """Passing junk on would let it be compared against a later, real id."""
    hello = {
        "type": "hello",
        "protocol": 1,
        "browser": {"name": "Test Chrome", "browser_run": junk},
    }
    assert bridge_daemon.browser_state(hello)["browser_run"] is None
    assert bridge_daemon.browser_state(hello)["name"] == "Test Chrome"


def test_a_run_id_at_the_top_level_of_the_hello_is_accepted_too() -> None:
    """So the daemon need not ship in lockstep with a companion that moves it."""
    state = bridge_daemon.browser_state(
        {"type": "hello", "protocol": 1, "browser_run": "top-level"}
    )
    assert state["browser_run"] == "top-level"


# Enough of a browser for the tab commands: windows the user may be looking at,
# tab groups that may already be ours, and a record of every call the worker
# makes, since what these tests are about is exactly which flags it passes.
_TAB_WORLD = """
const world = {windows: [], groups: [], created: null, updated: [], raised: []};
globalThis.__world = world;
chrome.windows.getAll = async () => world.windows.map(item => ({...item}));
chrome.windows.update = async (windowId, patch) => {
  world.raised.push({windowId, ...patch});
  return {id: windowId};
};
chrome.tabGroups.query = async (filter = {}) => world.groups
  .filter(item => filter.windowId === undefined || item.windowId === filter.windowId)
  .map(item => ({...item}));
chrome.tabGroups.update = async (groupId, patch) => ({id: groupId, ...patch});
chrome.tabs.create = async info => {
  world.created = {...info};
  return {id: 7, windowId: info.windowId ?? 1, active: Boolean(info.active),
          status: "complete", url: info.url, title: ""};
};
chrome.tabs.get = async tabId => ({
  id: tabId, windowId: world.created?.windowId ?? 1, active: false,
  status: "complete", url: "about:blank", title: ""});
chrome.tabs.update = async (tabId, patch) => {
  world.updated.push({tabId, ...patch});
  return {id: tabId, windowId: 1, active: Boolean(patch.active),
          status: "complete", url: patch.url || "about:blank", title: ""};
};
chrome.tabs.group = async ({groupId}) => groupId ?? 99;
"""

# A command is only answered on the socket it arrived on, and only after the
# handshake, so a test that wants to call one has to earn a verified socket.
_VERIFIED_SOCKET = """
const openSocket = async () => {
  await worker.connect();
  const socket = globalThis.__sockets[globalThis.__sockets.length - 1];
  socket.onopen();
  await globalThis.__handshake(socket, TOKEN);
  return socket;
};
const ask = async (socket, method, params) => {
  const before = socket.sent.length;
  socket.onmessage({data: JSON.stringify({type: "command", id: method, method, params})});
  await globalThis.__waitFor(
    () => socket.sent.length > before, "the answer to " + method);
  return JSON.parse(socket.sent[socket.sent.length - 1]);
};
"""


@requires_node
def test_selecting_a_driven_tab_stops_input_and_scripts_until_backgrounded() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY + _TAB_WORLD + _VERIFIED_SOCKET + """
        const socket = await openSocket();
        const sent = [];
        let active = false;
        chrome.tabs.get = async id => ({id, active, windowId: 1});
        chrome.debugger.sendCommand = async (target, method, params) => {
          if (method.startsWith("Input.") || method === "Runtime.evaluate")
            sent.push([target.tabId, method, params.userGesture]);
          return {};
        };
        const send = method => ask(socket, "cdp.send", {tabId: 7, method, params: {userGesture: true}});
        await send("Input.dispatchMouseEvent");
        active = true;
        const blocked = [];
        for (const method of ["Input.dispatchMouseEvent", "Input.insertText", "Input.dispatchKeyEvent",
                              "Input.dispatchTouchEvent", "Runtime.evaluate", "Emulation.setFocusEmulationEnabled"]) {
          blocked.push(await send(method));
        }
        blocked.push(await ask(socket, "tabs.navigate", {tabId: 7, url: "about:blank"}));
        blocked.push(await ask(socket, "tabs.remove", {tabId: 7}));
        active = false;
        await send("Runtime.evaluate");
        return {sent, blocked, updated: globalThis.__world.updated};
        """
    )
    assert all("User control" in answer_error(item) for item in outcome["blocked"])
    assert outcome["updated"] == []
    assert outcome["sent"] == [[7, "Input.dispatchMouseEvent", True], [7, "Runtime.evaluate", False]]


@requires_node
def test_a_new_tab_opens_behind_the_window_the_user_is_working_in() -> None:
    """The default has to be the polite one: the browser is not ours."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.windows = [
          {id: 1, focused: true, state: "normal"},
          {id: 2, focused: false, state: "minimized"},
          {id: 3, focused: false, state: "normal"}];
        const socket = await openSocket();
        const answer = await ask(socket, "tabs.create", {url: "about:blank", group: "AI"});
        return {answer, created: globalThis.__world.created, raised: globalThis.__world.raised};
        """
    )
    assert answer_error(outcome["answer"]) is None
    assert outcome["created"]["active"] is False
    # Not window 1, which the user is in, and not the minimized window 2, which
    # is the last place to leave work someone may want to look at.
    assert outcome["created"]["windowId"] == 3
    assert outcome["raised"] == [], "nothing may raise a window on its own"


@requires_node
def test_a_new_tab_joins_the_window_that_already_holds_the_agents_group() -> None:
    """Agent tabs cluster where the agent already works, not where the user does."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.windows = [
          {id: 1, focused: true}, {id: 2, focused: false}, {id: 3, focused: false}];
        globalThis.__world.groups = [
          {id: 10, title: "Other", windowId: 2}, {id: 11, title: "AI", windowId: 3}];
        const socket = await openSocket();
        await ask(socket, "tabs.create", {url: "about:blank", group: "AI"});
        return globalThis.__world.created;
        """
    )
    assert outcome["windowId"] == 3
    assert outcome["active"] is False


@requires_node
def test_the_agents_own_group_does_not_win_a_minimized_window() -> None:
    """A tab that is never painted cannot be photographed, group or no group.

    Chrome does not composite a minimized window, so a session parked there
    spends the full capture budget on every screenshot and then reports an
    obscured window - for good, and with nothing to point the user back at the
    window they minimized an hour ago. A duplicate group heading somewhere else
    is the cheaper mess by a wide margin.
    """
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.groups = [{id: 11, title: "AI", windowId: 3}];
        globalThis.__world.windows = [
          {id: 1, focused: true, state: "normal"},
          {id: 2, focused: false, state: "normal"},
          {id: 3, focused: false, state: "minimized"}];
        const socket = await openSocket();
        await ask(socket, "tabs.create", {url: "about:blank", group: "AI"});
        const elsewhere = {...globalThis.__world.created};

        // And with nowhere else to go, the user's own window still beats it: a
        // window that already exists is better than one Chrome would raise.
        globalThis.__world.windows = [
          {id: 1, focused: true, state: "normal"},
          {id: 3, focused: false, state: "minimized"}];
        const answer = await ask(socket, "tabs.create", {url: "about:blank", group: "AI"});
        return {elsewhere, answer, lastResort: globalThis.__world.created};
        """
    )
    assert outcome["elsewhere"]["windowId"] == 2, "the group's window is minimized"
    assert outcome["elsewhere"]["active"] is False
    assert answer_error(outcome["answer"]) is None
    assert outcome["lastResort"]["windowId"] == 1, "a minimized window is never the answer"
    assert outcome["lastResort"]["active"] is False


@requires_node
def test_legacy_active_flag_cannot_open_a_tab_in_front() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.windows = [{id: 1, focused: false}, {id: 2, focused: true}];
        globalThis.__world.groups = [{id: 11, title: "AI", windowId: 1}];
        const socket = await openSocket();
        await ask(socket, "tabs.create", {url: "about:blank", group: "AI", active: true});
        return globalThis.__world.created;
        """
    )
    assert outcome["active"] is False
    assert outcome["windowId"] == 1


@requires_node
def test_a_lone_window_gets_the_background_tab_rather_than_a_new_window() -> None:
    """A window of our own would raise itself, which is the interruption we avoid."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.windows = [{id: 5, focused: true}];
        const socket = await openSocket();
        const answer = await ask(socket, "tabs.create", {url: "about:blank", group: ""});
        return {answer, created: globalThis.__world.created};
        """
    )
    assert answer_error(outcome["answer"]) is None
    # The window it was given is the window it used: naming the only window there
    # is, rather than leaving the choice to Chrome, is what keeps a new window out
    # of it. (Chrome itself decides when no window is named - see the test above -
    # so an omitted windowId, not a call to chrome.windows.create, is the shape a
    # regression would take here.)
    assert outcome["created"] == {"url": "about:blank", "active": False, "windowId": 5}


@requires_node
def test_a_background_tab_prefers_the_focused_window_to_a_minimized_one() -> None:
    """Chrome does not paint a minimized window, and an unpainted tab cannot be seen.

    Every screenshot of a tab parked there spends the whole capture budget and
    comes back as the obscured-window error, for the life of the session. The
    user's own window is the lesser intrusion by far: their tab stays in front.
    """
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.windows = [
          {id: 1, focused: true, state: "normal"},
          {id: 2, focused: false, state: "minimized"}];
        const socket = await openSocket();
        await ask(socket, "tabs.create", {url: "about:blank", group: "AI"});
        return globalThis.__world.created;
        """
    )
    assert outcome["windowId"] == 1
    assert outcome["active"] is False


@requires_node
def test_a_window_that_closes_does_not_trigger_chrome_to_open_another() -> None:
    """The window is chosen and then used; a user can close it in between."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.windows = [
          {id: 1, focused: true, state: "normal"},
          {id: 3, focused: false, state: "normal"}];
        const attempts = [];
        chrome.tabs.create = async info => {
          attempts.push({...info});
          throw new Error("No window with id: 3.");
        };
        const socket = await openSocket();
        const answer = await ask(socket, "tabs.create", {url: "about:blank", group: "AI"});
        return {answer, attempts};
        """
    )
    assert "No window with id" in answer_error(outcome["answer"])
    assert outcome["attempts"] == [{"active": False, "url": "about:blank", "windowId": 3}]


@requires_node
def test_a_browser_with_no_window_refuses_background_tab_creation() -> None:
    """Chrome can outlive its last window, and a tab has to live in one."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.windows = [];
        const socket = await openSocket();
        const answer = await ask(socket, "tabs.create", {url: "about:blank", group: ""});
        return {answer, created: globalThis.__world.created};
        """
    )
    assert "Open a normal Chrome window" in answer_error(outcome["answer"])
    assert outcome["created"] is None


@requires_node
def test_navigating_does_not_pull_the_screen_to_the_agents_tab() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.windows = [{id: 1, focused: true}];
        const socket = await openSocket();
        await ask(socket, "tabs.navigate", {tabId: 7, url: "https://example.test/"});
        await ask(socket, "tabs.navigate", {tabId: 7, url: "https://example.test/2", active: true});
        return globalThis.__world.updated;
        """
    )
    assert outcome[0] == {"tabId": 7, "url": "https://example.test/"}
    assert "active" not in outcome[0], "the tab keeps whatever place the user gave it"
    assert outcome[1] == {"tabId": 7, "url": "https://example.test/2"}


@requires_node
def test_attaching_the_debugger_makes_a_hidden_tab_controllable() -> None:
    """Measured, not assumed: without this a background tab drops every keystroke."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        const sent = [];
        chrome.debugger.sendCommand = async (target, method, params) => {
          sent.push({tabId: target.tabId, method, params: params || null});
          return {};
        };
        const socket = await openSocket();
        const answer = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: "1"}});
        return {answer, sent};
        """
    )
    assert answer_error(outcome["answer"]) is None
    focus = [item for item in outcome["sent"]
             if item["method"] == "Emulation.setFocusEmulationEnabled"]
    assert focus == [{"tabId": 7, "method": "Emulation.setFocusEmulationEnabled",
                      "params": {"enabled": True}}]
    # It has to be in place before the first command the caller actually wanted,
    # or that command is the one that gets dropped.
    methods = [item["method"] for item in outcome["sent"]]
    assert methods.index("Emulation.setFocusEmulationEnabled") < methods.index("Runtime.evaluate")


@requires_node
def test_a_tab_that_could_not_be_configured_is_not_recorded_as_attached() -> None:
    """Recording a half-attached tab as done is how focus emulation goes missing.

    Chrome refuses a second attach whether the debugger holding the tab is this
    worker's own or a DevTools window the user opened, so an attach that "worked"
    proves nothing. The first command is what proves it, and until it answers the
    tab must stay unattached - otherwise one failure leaves the tab silently
    uncontrollable for the life of the worker: input accepted and dropped, no
    frames, timers clamped.
    """
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        const attaches = [];
        const sent = [];
        let detaches = 0;
        let failFirstEnable = true;
        chrome.debugger.attach = async target => { attaches.push(target.tabId); };
        chrome.debugger.detach = async () => { detaches += 1; };
        chrome.debugger.sendCommand = async (target, method, params) => {
          if (method === "Runtime.enable" && failFirstEnable) {
            failFirstEnable = false;
            throw new Error("Debugger is not attached to the tab with id: 7");
          }
          sent.push({method, params: params || null});
          return {};
        };
        const socket = await openSocket();
        const first = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: "1"}});
        const second = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: "2"}});
        return {first, second, attaches, detaches, methods: sent.map(item => item.method)};
        """
    )
    assert answer_error(outcome["first"]), "a tab that could not be set up must say so"
    assert answer_error(outcome["second"]) is None, "the next call must try again"
    assert outcome["attaches"] == [7, 7], "the failed attach was never retried"
    assert outcome["detaches"] == 1, "a half-open session was left behind"
    assert "Emulation.setFocusEmulationEnabled" in outcome["methods"]
    # And the command the caller actually asked for ran only after the setup.
    assert outcome["methods"].index("Emulation.setFocusEmulationEnabled") < outcome[
        "methods"
    ].index("Runtime.evaluate")


@requires_node
def test_a_stored_attachment_that_chrome_dropped_is_repaired() -> None:
    """The MV3 shelf may say attached after Chrome dropped the debugger itself."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        let attaches = 0;
        let firstProbe = true;
        const methods = [];
        chrome.debugger.attach = async () => { attaches += 1; };
        chrome.debugger.sendCommand = async (target, method) => {
          methods.push(method);
          if (method === "Runtime.enable" && firstProbe) {
            firstProbe = false;
            throw new Error("Debugger is not attached to the tab with id: 7");
          }
          return {};
        };
        const socket = await openSocket();
        const answer = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: "1"}});
        return {answer, attaches, methods, stored: globalThis.__session().bridge_state};
        """,
        prelude="globalThis.__seedSession({bridge_state: {attachedTabs: [7]}});",
    )
    assert answer_error(outcome["answer"]) is None
    assert outcome["attaches"] == 1
    assert outcome["methods"].count("Runtime.enable") == 2
    assert "Emulation.setFocusEmulationEnabled" in outcome["methods"]
    assert outcome["methods"][-1] == "Runtime.evaluate"
    assert outcome["stored"]["attachedTabs"] == [7]


@requires_node
def test_a_tab_another_debugger_holds_is_reported_rather_than_silently_broken() -> None:
    """DevTools open on the tab is the everyday case, and it must not read as fine."""
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        let attaches = 0;
        chrome.debugger.attach = async () => {
          attaches += 1;
          throw new Error("Another debugger is already attached to the tab with id: 7");
        };
        chrome.debugger.sendCommand = async (target, method) => {
          if (method === "Runtime.enable") {
            throw new Error("Debugger is not attached to the tab with id: 7");
          }
          return {};
        };
        const socket = await openSocket();
        const answer = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: "1"}});
        // The user closes DevTools and asks again.
        chrome.debugger.attach = async () => { attaches += 1; };
        chrome.debugger.sendCommand = async () => ({});
        const recovered = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: "1"}});
        return {answer, recovered, attaches};
        """
    )
    failure = answer_error(outcome["answer"])
    assert failure and "DevTools" in failure, "the agent cannot act on a bare CDP error"
    assert "7" in failure
    assert answer_error(outcome["recovered"]) is None, "closing DevTools must fix it"
    assert outcome["attaches"] == 2


@requires_node
def test_bring_to_front_rejects_missing_or_non_boolean_opt_in() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY
        + _TAB_WORLD
        + _VERIFIED_SOCKET
        + """
        globalThis.__world.windows = [{id: 1, focused: true}];
        const socket = await openSocket();
        const cdp = [];
        chrome.debugger.sendCommand = async (target, method) => {
          if (method === "Page.bringToFront") cdp.push(target);
          return {};
        };
        const params = {tabId: 7, method: "Page.bringToFront"};
        const legacy = await ask(socket, "tabs.activate", {tabId: 7});
        const defaultShow = await ask(socket, "cdp.send", params);
        const textShow = await ask(socket, "cdp.send", {...params, foreground: "true"});
        const requestOnly = await ask(socket, "cdp.send", {...params, foreground: true});
        const optedIn = await ask(socket, "cdp.send", {...params, foreground: true, hostForeground: true});
        return {legacy, defaultShow, textShow, requestOnly, optedIn, cdp,
                updated: globalThis.__world.updated, raised: globalThis.__world.raised};
        """
    )
    assert "Unknown bridge method" in answer_error(outcome["legacy"])
    assert "foreground: true" in answer_error(outcome["defaultShow"])
    assert "foreground: true" in answer_error(outcome["textShow"])
    assert "host has not enabled" in answer_error(outcome["requestOnly"])
    assert answer_error(outcome["optedIn"]) is None
    assert outcome["cdp"] == [{"tabId": 7}]
    assert outcome["updated"] == outcome["raised"] == []


@requires_node
def test_replacement_does_not_redirect_input_to_a_different_tab() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFIED_SOCKET + """
        const socket = await openSocket();
        globalThis.__replaced(8, 7);
        const input = [];
        chrome.debugger.sendCommand = async (target, method) => {
          if (method.startsWith("Input.")) input.push(target);
          return {};
        };
        const refused = await ask(socket, "cdp.send", {tabId: 7, method: "Input.dispatchKeyEvent"});
        const resolved = await ask(socket, "tabs.resolve", {tabId: 7});
        return {refused, resolved, input};
        """,
        prelude="chrome.tabs.onReplaced = {addListener: fn => { globalThis.__replaced = fn; }};",
    )
    assert "Chrome replaced it with tab 8" in answer_error(outcome["refused"])
    assert outcome["resolved"]["result"]["replaced_by"] == 8
    assert outcome["input"] == []


@requires_node
def test_iframe_input_uses_the_frame_id_from_the_owning_tab() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFIED_SOCKET + """
        const attached = [], input = [];
        chrome.debugger.sendCommand = async (target, method, params) => {
          if (method === "Runtime.evaluate") return {result: {value: {src: "https://same.test/"}}};
          if (method === "DOM.getDocument") return {root: {nodeId: 1}};
          if (method === "DOM.querySelector") return {nodeId: 2};
          if (method === "DOM.describeNode") return {node: {frameId: "frame-" + target.tabId}};
          if (method === "Target.attachToTarget") {
            attached.push(params.targetId);
            return {sessionId: "session-" + target.tabId};
          }
          if (method.startsWith("Input.")) input.push(target);
          return {};
        };
        const socket = await openSocket();
        await ask(socket, "frames.resolve", {tabId: 7, selector: "iframe"});
        await ask(socket, "frames.resolve", {tabId: 8, selector: "iframe"});
        const key = {tabId: 7, method: "Input.dispatchKeyEvent"};
        const refused = await ask(socket, "cdp.send", {...key, sessionId: "session-8"});
        const allowed = await ask(socket, "cdp.send", {...key, sessionId: "session-7"});
        return {attached, input, refused, allowed};
        """
    )
    assert outcome["attached"] == ["frame-7", "frame-8"]
    assert "does not belong to tab 7" in answer_error(outcome["refused"])
    assert answer_error(outcome["allowed"]) is None
    assert outcome["input"] == [{"tabId": 7, "sessionId": "session-7"}]


def test_a_first_frame_that_is_not_an_object_is_refused_with_a_reason() -> None:
    with _running_daemon() as daemon:
        for frame in ("not json at all", "123", "[1, 2]", "null"):
            with _companion_socket(daemon.port) as websocket:
                websocket.send(frame)
                with pytest.raises(ConnectionClosed) as rejection:
                    websocket.recv(timeout=5.0)
            closed = rejection.value.rcvd
            assert closed.code == 1008, frame
            assert "JSON object" in closed.reason, frame
        assert daemon.connected is False


def test_two_mcp_servers_hold_commands_in_flight_at_the_same_time() -> None:
    """The whole point of the daemon: a second agent must not be locked out."""
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port)
        try:
            with _attached_client(daemon) as first, _attached_client(daemon) as second:
                assert first.wait_connected(2.0) and second.wait_connected(2.0)
                assert daemon.client_count == 2

                answers: dict[str, object] = {}
                callers = [
                    threading.Thread(
                        target=lambda name=name, client=client: answers.__setitem__(
                            name, client.request("tabs.list", timeout=10.0)
                        )
                    )
                    for name, client in (("first", first), ("second", second))
                ]
                for caller in callers:
                    caller.start()

                commands = [companion.take_command(), companion.take_command()]
                assert commands[0]["id"] != commands[1]["id"], "ids were not mapped per client"
                # Answering out of order is what proves the daemon routes by the
                # id it minted rather than by whoever asked last.
                companion.answer(commands[1], ["for the second caller"])
                companion.answer(commands[0], ["for the first caller"])
                for caller in callers:
                    caller.join(timeout=5.0)

                assert set(answers) == {"first", "second"}
                assert sorted(str(answer) for answer in answers.values()) == [
                    "['for the first caller']",
                    "['for the second caller']",
                ]
                assert answers["first"] != answers["second"]
        finally:
            companion.close()


def test_the_daemon_never_mistakes_a_local_client_for_the_browser(monkeypatch) -> None:
    """An MCP server holding the token must not make the companion look present."""
    monkeypatch.setattr(chrome_bridge, "chrome_running", lambda: True)
    with _running_daemon() as daemon:
        with _attached_client(daemon) as client:
            assert client.wait_connected(0.5) is False
            assert daemon.connected is False
            assert daemon.status()["clients"] == 1
            with pytest.raises(ChromeBridgeError) as failure:
                client.request("tabs.list", timeout=1.0)
            assert "not connected" in str(failure.value)


def test_a_command_in_flight_fails_when_the_daemon_dies_instead_of_hanging() -> None:
    with _running_daemon() as daemon:
        companion = _FakeCompanion(daemon.port)
        try:
            with _attached_client(daemon) as client:
                assert client.wait_connected(2.0)
                failures: list[BaseException] = []

                def ask() -> None:
                    try:
                        client.request("tabs.list", timeout=30.0)
                    except BaseException as exc:  # noqa: BLE001 - the test inspects it
                        failures.append(exc)

                caller = threading.Thread(target=ask)
                caller.start()
                companion.take_command()  # taken and deliberately never answered
                daemon.shutdown()

                caller.join(timeout=10.0)
                assert not caller.is_alive(), "the caller waited out its own timeout"
                assert len(failures) == 1
                assert isinstance(failures[0], ChromeBridgeError)
                assert "daemon" in str(failures[0])
        finally:
            companion.close()


def test_a_daemon_of_the_same_version_is_left_alone() -> None:
    spawns: list[int] = []
    with _running_daemon(version="4.5.6") as daemon:
        with _attached_client(daemon, version="4.5.6", spawn=spawns.append) as client:
            status = client.status(0.0)
            assert status["daemon"]["linked"] and status["daemon"]["version"] == "4.5.6"
            assert spawns == [], "a matching daemon was replaced for no reason"
            assert daemon.stopped is False


def test_versions_are_ranked_component_wise_rather_than_as_text() -> None:
    """The one comparison where text and releases disagree decides an eviction."""
    assert "1.3.10" < "1.3.9", "the string order this must not use"
    assert bridge_daemon.compare_versions("1.3.10", "1.3.9") == 1
    assert bridge_daemon.compare_versions("1.3.9", "1.3.10") == -1
    assert bridge_daemon.compare_versions("1.3.9", "1.3.9") == 0
    # A missing trailing component is a zero, not a smaller release.
    assert bridge_daemon.compare_versions("1.3", "1.3.0") == 0
    assert bridge_daemon.compare_versions("1.4", "1.3.9") == 1
    # A label is not a release: 1.3.10-rc1 and 1.3.10 are the same code here, and
    # neither may evict the other over the suffix alone.
    assert bridge_daemon.compare_versions("1.3.10-rc1", "1.3.10") == 0
    assert bridge_daemon.compare_versions("0.0.1-stale", "9.9.9") == -1
    # Unrankable is an answer of its own, not an arbitrary side of zero.
    assert bridge_daemon.compare_versions("dev", "1.3.9") is None
    assert bridge_daemon.compare_versions("dev", "dev") == 0


def test_a_daemon_newer_than_this_server_is_used_rather_than_replaced() -> None:
    """A long-lived MCP server outlives the checkout it was started from.

    ``git pull`` does not touch the running process, so its ``__version__`` stays
    at the revision it imported while every daemon started from ``main.py`` on
    disk reports the new one. Treating that as a fault was unfixable by
    construction: the server evicted the newer daemon, started a replacement from
    the same updated file, and was handed the same newer version again - twice,
    and then it gave up and blamed a second checkout that did not exist.
    """
    port = _free_port()
    spawned: list[BridgeDaemon] = []

    def spawn_from_disk(_port: int) -> None:
        # Whatever this server starts comes from the checkout, which is ahead.
        replacement = BridgeDaemon(port=port, token=TEST_TOKEN, version="1.3.9")
        replacement.start()
        spawned.append(replacement)

    daemon = BridgeDaemon(port=port, token=TEST_TOKEN, version="1.3.9")
    daemon.start()
    client = ChromeBridge(
        port=port,
        token=TEST_TOKEN,
        version="1.3.8",
        spawn=spawn_from_disk,
        connect_timeout=20.0,
    )
    try:
        client.start()
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            status = client.status(0.0)
            if status["daemon"]["linked"] or status["startup_error"]:
                break
            time.sleep(0.05)
        status = client.status(0.0)
        assert status["startup_error"] is None, status["startup_error"]
        assert status["daemon"]["linked"], status
        assert status["daemon"]["version"] == "1.3.9"
        assert status["daemon"]["server_version"] == "1.3.8"
        assert not daemon.stopped, "the newer daemon was evicted by an older server"
        assert spawned == [], "an older server started a daemon over a newer one"
    finally:
        client.shutdown()
        daemon.shutdown()
        for replacement in spawned:
            replacement.shutdown()


def test_the_reported_daemon_version_is_the_one_the_error_names() -> None:
    """One answer must not name two daemons.

    ``version`` and ``pid`` used to be written only on a link that succeeded and
    cleared by nothing, so a server that had once linked to a matching daemon
    reported that dead daemon's numbers next to a ``startup_error`` about the
    process actually holding the port - the field a reader consults to check the
    claim contradicted the claim.
    """
    port = _free_port()
    spawned: list[BridgeDaemon] = []

    def spawn_stale(_port: int) -> None:
        replacement = BridgeDaemon(port=port, token=TEST_TOKEN, version="0.0.1-stale")
        replacement.start()
        spawned.append(replacement)

    matching = BridgeDaemon(port=port, token=TEST_TOKEN, version="9.9.9")
    matching.start()
    client = ChromeBridge(
        port=port,
        token=TEST_TOKEN,
        version="9.9.9",
        spawn=spawn_stale,
        connect_timeout=20.0,
    )
    try:
        client.start()
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and not client.status(0.0)["daemon"]["linked"]:
            time.sleep(0.05)
        assert client.status(0.0)["daemon"]["version"] == "9.9.9"

        # The port changes hands under the running server, exactly as it does
        # when a daemon exits on its idle timer and something else starts one.
        matching.shutdown()
        stale = BridgeDaemon(port=port, token=TEST_TOKEN, version="0.0.1-stale")
        stale.start()
        spawned.append(stale)
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and not client.status(0.0)["startup_error"]:
            time.sleep(0.1)

        status = client.status(0.0)
        error = status["startup_error"] or ""
        assert "0.0.1-stale" in error, error
        assert status["daemon"]["version"] == "0.0.1-stale", status
        assert status["daemon"]["server_version"] == "9.9.9", status
        assert "9.9.9" in error, error
    finally:
        client.shutdown()
        matching.shutdown()
        for daemon in spawned:
            daemon.shutdown()


def test_two_checkouts_on_one_port_settle_on_the_newer_daemon() -> None:
    """Two clones sharing the port must converge, not take turns evicting."""
    port = _free_port()
    started: list[BridgeDaemon] = []

    def spawn_new(_port: int) -> None:
        replacement = BridgeDaemon(port=port, token=TEST_TOKEN, version="1.3.10")
        replacement.start()
        started.append(replacement)

    old_daemon = BridgeDaemon(port=port, token=TEST_TOKEN, version="1.3.9")
    old_daemon.start()
    started.append(old_daemon)
    # The old checkout's server is already using the daemon its own clone started.
    old_client = ChromeBridge(port=port, token=TEST_TOKEN, version="1.3.9", spawn=False)
    new_client = ChromeBridge(
        port=port,
        token=TEST_TOKEN,
        version="1.3.10",
        spawn=spawn_new,
        connect_timeout=20.0,
    )
    try:
        old_client.start()
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and not old_client.status(0.0)["daemon"]["linked"]:
            time.sleep(0.05)
        assert old_client.status(0.0)["daemon"]["version"] == "1.3.9"

        # The newer clone comes up and does replace the older daemon: it is the
        # one case where an eviction is right.
        new_client.start()
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and not new_client.status(0.0)["daemon"]["linked"]:
            time.sleep(0.05)
        assert new_client.status(0.0)["daemon"]["version"] == "1.3.10"
        assert old_daemon.stopped

        # And the older clone follows it there instead of starting the fight over.
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and (
            old_client.status(0.0)["daemon"]["version"] != "1.3.10"
        ):
            time.sleep(0.1)
        status = old_client.status(0.0)
        assert status["daemon"]["linked"], status
        assert status["daemon"]["version"] == "1.3.10", status
        assert status["startup_error"] is None, status
        assert len(started) == 2, started
        assert not started[-1].stopped, "the newer daemon was evicted by the older clone"
    finally:
        old_client.shutdown()
        new_client.shutdown()
        for daemon in started:
            daemon.shutdown()


def test_a_daemon_speaking_another_protocol_is_refused_by_name(monkeypatch) -> None:
    """A refusal has to name what is incompatible, not what merely differs.

    Versions differing is not a reason two processes cannot work together; the
    frames differing is. So this is the only skew that ends in a refusal, and the
    message says which protocol each side speaks.
    """
    monkeypatch.setattr(bridge_daemon, "PROTOCOL", chrome_bridge.PROTOCOL + 1)
    port = _free_port()
    spawns: list[int] = []
    daemon = BridgeDaemon(port=port, token=TEST_TOKEN, version="2.0.0")
    daemon.start()
    client = ChromeBridge(
        port=port,
        token=TEST_TOKEN,
        version="1.3.10",
        spawn=spawns.append,
        connect_timeout=10.0,
    )
    try:
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and not client.status(0.0)["startup_error"]:
            time.sleep(0.05)
        status = client.status(0.0)
        error = status["startup_error"] or ""
        # The daemon of another revision never answers the hello, so its close
        # reason is the only thing there is to report - and it carries the number.
        assert "bridge protocol" in error, error
        assert str(chrome_bridge.PROTOCOL) in error and str(bridge_daemon.PROTOCOL) in error
        assert not status["daemon"]["linked"]
        assert not daemon.stopped, "a daemon we cannot speak to is not ours to stop"
        assert spawns == [], "the port was not free, so nothing may be started on it"
    finally:
        client.shutdown()
        daemon.shutdown()


def test_a_version_conflict_clears_itself_once_the_other_side_is_gone(monkeypatch) -> None:
    """The latch describes another process, so it cannot outlive that process.

    Latching the conflict is right - retrying in a loop is the tug-of-war it
    reports - but a latch that never lifts turns a passing collision into a
    server that has to be restarted by hand, which is what a user was left doing.
    """
    monkeypatch.setattr(chrome_bridge, "DAEMON_RECHECK_SECONDS", 0.5)
    port = _free_port()
    spawned: list[BridgeDaemon] = []

    def spawn_stale(_port: int) -> None:
        replacement = BridgeDaemon(port=port, token=TEST_TOKEN, version="0.0.1-stale")
        replacement.start()
        spawned.append(replacement)

    first = BridgeDaemon(port=port, token=TEST_TOKEN, version="0.0.1-stale")
    first.start()
    spawned.append(first)
    client = ChromeBridge(
        port=port,
        token=TEST_TOKEN,
        version="9.9.9",
        spawn=spawn_stale,
        connect_timeout=20.0,
    )
    current: BridgeDaemon | None = None
    try:
        client.start()
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and not client.status(0.0)["startup_error"]:
            time.sleep(0.1)
        assert "0.0.1-stale" in (client.status(0.0)["startup_error"] or "")
        replacements_made = len(spawned)

        # The other checkout is stopped and a current daemon takes the port - the
        # fix a user would apply by hand. Nothing restarts this server.
        for daemon in spawned:
            daemon.shutdown()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not all(d.stopped for d in spawned):
            time.sleep(0.05)
        current = BridgeDaemon(port=port, token=TEST_TOKEN, version="9.9.9")
        current.start()

        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline and not client.status(0.0)["daemon"]["linked"]:
            time.sleep(0.1)
        status = client.status(0.0)
        assert status["daemon"]["linked"], status
        assert status["daemon"]["version"] == "9.9.9", status
        assert status["startup_error"] is None, status
        # Looking again is passive: the re-check started no daemon of its own.
        assert len(spawned) == replacements_made, spawned
    finally:
        client.shutdown()
        for daemon in spawned:
            daemon.shutdown()
        if current is not None:
            current.shutdown()


def test_a_daemon_running_other_code_is_replaced_before_any_command() -> None:
    """A daemon spawned before a git pull would keep serving the code it started with."""
    port = _free_port()
    replacements: list[BridgeDaemon] = []

    def spawn_current(_port: int) -> None:
        replacement = BridgeDaemon(port=port, token=TEST_TOKEN, version="9.9.9")
        replacement.start()
        replacements.append(replacement)

    stale = BridgeDaemon(port=port, token=TEST_TOKEN, version="0.0.1-stale")
    stale.start()
    client = ChromeBridge(
        port=port, token=TEST_TOKEN, version="9.9.9", spawn=spawn_current, connect_timeout=20.0
    )
    try:
        client.start()
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and not client.status(0.0)["daemon"]["linked"]:
            time.sleep(0.1)
        status = client.status(0.0)
        assert status["daemon"]["linked"], status
        assert status["daemon"]["version"] == "9.9.9"
        assert len(replacements) == 1
        assert stale.stopped, "the outdated daemon was left running"
    finally:
        client.shutdown()
        stale.shutdown()
        for replacement in replacements:
            replacement.shutdown()


def test_a_replacement_that_is_also_outdated_stops_instead_of_looping() -> None:
    """Two checkouts fighting over the port must end in one error, not forever."""
    port = _free_port()
    spawned: list[BridgeDaemon] = []

    def spawn_stale(_port: int) -> None:
        replacement = BridgeDaemon(port=port, token=TEST_TOKEN, version="0.0.1-stale")
        replacement.start()
        spawned.append(replacement)

    first = BridgeDaemon(port=port, token=TEST_TOKEN, version="0.0.1-stale")
    first.start()
    client = ChromeBridge(
        port=port, token=TEST_TOKEN, version="9.9.9", spawn=spawn_stale, connect_timeout=20.0
    )
    try:
        assert client.wait_connected(1.0) is False
        deadline = time.monotonic() + 25.0
        while time.monotonic() < deadline and not client.status(0.0)["startup_error"]:
            time.sleep(0.1)
        error = client.status(0.0)["startup_error"] or ""
        assert "9.9.9" in error and "0.0.1-stale" in error, error
        assert len(spawned) <= chrome_bridge.MAX_DAEMON_REPLACEMENTS, spawned

        # Latched: further calls report the skew instead of restarting the fight.
        attempts = len(spawned)
        with pytest.raises(ChromeBridgeError) as failure:
            client.request("tabs.list", timeout=1.0)
        assert "0.0.1-stale" in str(failure.value)
        assert len(spawned) == attempts
    finally:
        client.shutdown()
        first.shutdown()
        for daemon in spawned:
            daemon.shutdown()


def test_the_daemon_exits_once_neither_the_browser_nor_a_client_is_left() -> None:
    """Nothing registers the daemon for autostart, so nothing may leak it either."""
    with _running_daemon(idle_seconds=0.5) as daemon:
        companion = _FakeCompanion(daemon.port)
        try:
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and not daemon.connected:
                time.sleep(0.05)
            assert daemon.connected
            time.sleep(1.0)
            assert not daemon.stopped, "a connected companion kept nobody alive"
        finally:
            companion.close()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not daemon.stopped:
            time.sleep(0.05)
        assert daemon.stopped, "the idle daemon stayed up"


def test_the_command_line_stops_a_daemon_and_says_so_when_there_is_none() -> None:
    """A daemon outlives the checkout that started it, so it must be stoppable."""
    port = _free_port()
    command = [sys.executable, str(PROJECT_ROOT / "main.py"), "--bridge", "--stop"]
    environment = dict(os.environ, WEB_SEARCH_NEO_BRIDGE_PORT=str(port))

    idle = subprocess.run(
        command, env=environment, capture_output=True, text=True, timeout=120
    )
    assert idle.returncode == 0, idle.stderr
    assert "No bridge daemon" in idle.stdout

    # The daemon holds the machine secret, because that is the only one the
    # command line can present: it is started from a plain checkout.
    daemon = BridgeDaemon(port=port, version=main.__version__)
    daemon.start()
    try:
        stopped = subprocess.run(
            command, env=environment, capture_output=True, text=True, timeout=120
        )
        assert stopped.returncode == 0, stopped.stderr
        assert "asked to stop" in stopped.stdout
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not daemon.stopped:
            time.sleep(0.05)
        assert daemon.stopped
    finally:
        daemon.shutdown()


def test_two_servers_starting_together_converge_on_one_daemon() -> None:
    """The loser of the bind race becomes a client rather than reporting failure."""
    port = _free_port()
    clients = [
        ChromeBridge(port=port, spawn=chrome_bridge.spawn_bridge_daemon, connect_timeout=45.0)
        for _ in range(2)
    ]
    try:
        starters = [threading.Thread(target=client.start) for client in clients]
        for starter in starters:
            starter.start()
        for starter in starters:
            starter.join(timeout=60.0)

        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline and not all(
            client.status(0.0)["daemon"]["linked"] for client in clients
        ):
            time.sleep(0.2)

        states = [client.status(0.0) for client in clients]
        assert all(state["daemon"]["linked"] for state in states), states
        assert states[0]["daemon"]["pid"] == states[1]["daemon"]["pid"], states
        assert all(state["startup_error"] is None for state in states), states
    finally:
        # The second client has to let go first: a client still watching the link
        # would answer the stop by starting another daemon.
        for client in clients[1:]:
            client.shutdown()
        clients[0].stop_daemon("the test is over")
        clients[0].shutdown()

    def port_released(seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            with socket.socket() as probe:
                probe.settimeout(1.0)
                if probe.connect_ex(("127.0.0.1", port)) != 0:
                    return True
            time.sleep(0.2)
        return False

    # Under a loaded machine the first stop can race the link being re-formed;
    # a fresh, non-spawning client asks once more before the test gives up.
    if not port_released(15.0):
        retry = ChromeBridge(port=port, spawn=False, connect_timeout=15.0)
        try:
            retry.stop_daemon("the test is over (retry)")
        finally:
            retry.shutdown()
        assert port_released(15.0), "the spawned daemon is still holding the port"


class _FakeBridge:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def request(self, method: str, params: dict | None = None, timeout: float = 20.0):
        params = params or {}
        self.calls.append((method, params))
        if method == "tabs.create":
            return {"id": 41, "url": params["url"], "title": "", "group": params["group"]}
        if method == "tabs.get":
            return {"id": 41, "url": "https://example.test/", "title": "Example", "group": "Existing"}
        if method == "tabs.activate":
            return {"id": 41, "url": "https://example.test/", "title": "Example", "group": "Existing"}
        if method == "tabs.navigate":
            return {"id": 41, "url": params["url"], "title": "Example", "group": "AI"}
        if method == "cdp.send":
            expression = params["params"].get("expression", "")
            if "document.querySelector" in expression:
                return {"result": {"type": "boolean", "value": True}}
            return {"result": {"type": "undefined"}}
        if method == "debugger.attach":
            return {"tab_id": params["tabId"], "attached": True, "reused": False, "total_ms": 1}
        if method == "debugger.detach":
            return {"detached": True}
        if method == "tabs.remove":
            return {"removed": True, "id": params["tabId"]}
        if method == "events.subscribe":
            return {"started_at": 1700000000000, "seq": 0, "domains": params["domains"]}
        if method == "events.get":
            return {
                "entries": [],
                "next_seq": params["since_seq"],
                "dropped": {"console": 0, "network": 0},
                "started_at": 1700000000000,
                "truncated": False,
            }
        if method == "events.clear":
            return {"cleared": params.get("kinds", ["console", "network"]), "seq": 12}
        if method == "events.unsubscribe":
            return {"domains": []}
        if method == "network.body":
            return {"request_id": params["requestId"], "mime": "application/json", "body": "{}"}
        raise AssertionError(method)


class _FileInputBridge(_FakeBridge):
    """Record the execution context used by the bridge file-input path."""

    def __init__(self, *, same_origin: bool = True) -> None:
        super().__init__()
        self.same_origin = same_origin
        self.runtime_expressions: list[dict] = []
        self.file_commands: list[dict] = []

    def request(self, method: str, params: dict | None = None, timeout: float = 20.0):
        params = params or {}
        if method == "frames.resolve":
            self.calls.append((method, params))
            return {
                "sameOrigin": self.same_origin,
                "sessionId": None if self.same_origin else "iframe-session",
            }
        if method == "cdp.send":
            cdp_method = params.get("method")
            if cdp_method == "Runtime.evaluate":
                self.runtime_expressions.append(params)
                if params["params"].get("returnByValue", True):
                    # The page-side hold and release of the input (cdp/element_handles).
                    return {"result": {"type": "boolean", "value": True}}
                return {"result": {"type": "object", "objectId": "file-input"}}
            if cdp_method == "DOM.setFileInputFiles":
                self.file_commands.append(params)
                return {"result": {}}
        return super().request(method, params, timeout)


def test_same_origin_frame_upload_resolves_the_file_input_inside_that_frame() -> None:
    bridge = _FileInputBridge(same_origin=True)
    driver = ChromeBridgeDriver(bridge=bridge, tab_group="AI")
    driver.switch_to.frame(ChromeBridgeElement(driver, "#picker"))

    driver.set_file_input_files("input[type=file]", ["C:\\tmp\\resume.pdf"])

    expression = bridge.runtime_expressions[-1]["params"]["expression"]
    assert "document.querySelector(\"#picker\")" in expression
    assert "contentWindow, document=window.document" in expression
    assert bridge.file_commands[-1]["params"]["objectId"] == "file-input"
    assert bridge.file_commands[-1]["sessionId"] is None


def test_cross_origin_frame_upload_keeps_the_child_target_session() -> None:
    bridge = _FileInputBridge(same_origin=False)
    driver = ChromeBridgeDriver(bridge=bridge, tab_group="AI")
    driver.switch_to.frame(ChromeBridgeElement(driver, "#picker"))

    driver.set_file_input_files("input[type=file]", ["C:\\tmp\\resume.pdf"])

    assert "#picker" not in bridge.runtime_expressions[-1]["params"]["expression"]
    assert bridge.runtime_expressions[-1]["sessionId"] == "iframe-session"
    assert bridge.file_commands[-1]["sessionId"] == "iframe-session"


def test_driver_opens_new_tabs_in_ai_group_without_taking_the_screen() -> None:
    bridge = _FakeBridge()
    driver = ChromeBridgeDriver(bridge=bridge, tab_group="AI")
    driver.get("https://example.test/")
    assert driver.tab_id == 41
    assert driver.actual_tab_group == "AI"
    assert bridge.calls[0] == (
        "tabs.create",
        {"url": "about:blank", "group": "AI", "active": False},
    )
    navigations = [params for method, params in bridge.calls if method == "tabs.navigate"]
    assert navigations and navigations[0]["url"] == "https://example.test/"
    # The user's view is theirs: an agent navigating its own tab must not pull
    # the screen away from whatever they are reading in another one.
    assert all("active" not in params for params in navigations)
    assert all(method != "tabs.activate" for method, _ in bridge.calls)


def test_driver_claims_an_existing_tab_without_raising_it() -> None:
    bridge = _FakeBridge()
    driver = ChromeBridgeDriver(bridge=bridge, tab_id=41, tab_group="AI")
    assert driver.actual_tab_group == "Existing"
    # 1.30: the debugger is attached as its own step, before anything is asked of the tab
    assert [method for method, _ in bridge.calls] == ["tabs.get", "debugger.attach", "events.subscribe"]
    assert all(method != "tabs.create" for method, _ in bridge.calls)


def test_a_screenshot_waits_longer_than_a_script_and_says_why_when_it_cannot() -> None:
    """A capture of a window nothing is painting takes seconds, not milliseconds."""

    class _SlowScreenshots(_FakeBridge):
        def request(self, method: str, params: dict | None = None, timeout: float = 20.0):
            params = params or {}
            if method == "cdp.send" and params["method"] == "Page.captureScreenshot":
                self.calls.append((params["method"], {"timeout": timeout}))
                raise TimeoutError("Chrome bridge command 'cdp.send' timed out")
            return super().request(method, params, timeout)

    bridge = _SlowScreenshots()
    driver = ChromeBridgeDriver(bridge=bridge, tab_group="AI")
    driver.set_script_timeout(15.0)
    with pytest.raises(TimeoutError) as failure:
        driver.execute_cdp_cmd("Page.captureScreenshot", {"format": "png"})
    waited = dict(bridge.calls)["Page.captureScreenshot"]["timeout"]
    assert waited == chrome_bridge.SCREENSHOT_TIMEOUT > 15.0
    # The agent can act on this; "cdp.send timed out" only tells it to give up.
    assert "Never call show" in str(failure.value)
    assert "page_elements/page_text" in str(failure.value)


def test_viewport_capture_uses_background_frame_without_activating_tab() -> None:
    import base64
    class FrameBridge(_FakeBridge):
        def request(self, method, params=None, timeout=20.0):
            if method == 'capture.viewport':
                self.calls.append((method, params))
                assert timeout == 12.0
                return {'data': base64.b64encode(b'png-proof').decode()}
            return super().request(method, params, timeout)
    bridge = FrameBridge()
    driver = ChromeBridgeDriver(bridge=bridge)
    assert driver.get_screenshot_as_png() == b'png-proof'
    assert ('capture.viewport', {'tabId': 41}) in bridge.calls
    assert not any(method in {'tabs.activate', 'Page.bringToFront'} for method, _ in bridge.calls)


def test_a_background_driver_can_still_be_told_to_show_the_tab() -> None:
    """Background mode is a default, not a cage: "show me" stays one call away."""
    bridge = _FakeBridge()
    driver = ChromeBridgeDriver(bridge=bridge, tab_group="AI")
    with pytest.raises(ValueError, match="foreground: true"):
        driver.activate_tab()
    driver.activate_tab(foreground=True)
    driver.get("https://example.test/")
    assert ("cdp.send", {"tabId": 41, "method": "Page.bringToFront", "params": {}, "foreground": True}) in bridge.calls
    assert bridge.calls[-1] == ("tabs.navigate", {"tabId": 41, "url": "https://example.test/"})


def test_driver_keeps_held_modifier_across_atomic_key_actions() -> None:
    bridge = _FakeBridge()
    driver = ChromeBridgeDriver(bridge=bridge, tab_group="AI")
    driver.perform_key_events([{"type": "down", "key": "\ue008"}])
    driver.perform_key_events(
        [{"type": "down", "key": "W"}, {"type": "up", "key": "W"}]
    )
    driver.perform_key_events([{"type": "up", "key": "\ue008"}])

    key_commands = [
        params["params"]
        for method, params in bridge.calls
        if method == "cdp.send" and params["method"] == "Input.dispatchKeyEvent"
    ]
    w_down = next(item for item in key_commands if item["key"] == "W" and item["type"] == "keyDown")
    assert w_down["modifiers"] & 8


def test_driver_wraps_the_new_event_commands() -> None:
    bridge = _FakeBridge()
    driver = ChromeBridgeDriver(bridge=bridge, tab_group="AI")

    subscribed = driver.subscribe_events(["console", "Network"], include_headers=True)
    events = driver.get_events(
        kinds=["network"],
        since_seq=12,
        limit=50,
        level="warn",
        contains="timeout",
        url_pattern=r"api\.test",
        types=["XHR"],
        only_errors=True,
    )
    driver.clear_events(["console"])
    driver.unsubscribe_events(["network"])
    body = driver.get_network_body("42")
    closed = driver.close_tab()

    sent = dict(bridge.calls)
    assert subscribed["domains"] == ["console", "network"]
    assert sent["events.subscribe"] == {
        "tabId": 41,
        "domains": ["console", "network"],
        "include_headers": True,
    }
    assert sent["events.get"] == {
        "tabId": 41,
        "since_seq": 12,
        "limit": 50,
        "only_errors": True,
        "kinds": ["network"],
        "level": "warn",
        "contains": "timeout",
        "url_pattern": r"api\.test",
        "types": ["XHR"],
    }
    assert events["next_seq"] == 12
    assert sent["events.clear"] == {"tabId": 41, "kinds": ["console"]}
    assert sent["events.unsubscribe"] == {"tabId": 41, "domains": ["network"]}
    assert sent["network.body"] == {"tabId": 41, "requestId": "42"}
    assert body["mime"] == "application/json"
    assert closed == {"removed": True, "id": 41}


def test_driver_close_tab_survives_a_bridge_error() -> None:
    class _BrokenBridge(_FakeBridge):
        def request(self, method: str, params: dict | None = None, timeout: float = 20.0):
            if method == "tabs.remove":
                raise RuntimeError("tab is already gone")
            return super().request(method, params, timeout)

    driver = ChromeBridgeDriver(bridge=_BrokenBridge(), tab_group="AI")
    assert driver.close_tab() == {"removed": False, "id": 41}


@requires_node
def test_console_types_map_onto_agent_levels() -> None:
    levels = _node_eval(
        """
        const types = ["debug", "log", "info", "dir", "dirxml", "table", "trace", "count",
          "timeEnd", "startGroup", "groupEnd", "warning", "error", "assert", "unheard-of"];
        return Object.fromEntries(types.map(type => [type, events.consoleLevel(type)]));
        """
    )
    assert levels == {
        "debug": "debug",
        "log": "info",
        "info": "info",
        "dir": "info",
        "dirxml": "info",
        "table": "info",
        "trace": "info",
        "count": "info",
        "timeEnd": "info",
        "startGroup": "info",
        "groupEnd": "info",
        "warning": "warn",
        "error": "error",
        "assert": "error",
        "unheard-of": "info",
    }


@requires_node
def test_console_entry_formats_arguments_and_keeps_error_stacks() -> None:
    result = _node_eval(
        """
        const stackTrace = {callFrames: [
          {functionName: "run", url: "https://site.test/app.js", lineNumber: 41, columnNumber: 7},
          {functionName: "boot", url: "https://site.test/app.js", lineNumber: 3, columnNumber: 1},
        ]};
        const args = [
          {type: "string", value: "hello"},
          {type: "number", value: 42},
          {type: "object", preview: {subtype: "array", properties: [{value: "1"}, {value: "2"}]}},
          {type: "object", preview: {description: "Object", properties: [{name: "hp", value: "3"}]}},
          {type: "object", description: "Error: boom"},
          {type: "string", value: "x".repeat(500)},
        ];
        const info = events.consoleEntry({type: "log", args, stackTrace},
          {seq: 7, ts: 1700000000000, frame: null});
        const failure = events.consoleEntry({type: "error", args: [{value: "nope"}], stackTrace},
          {seq: 8, ts: 1700000000001, frame: "S1"});
        const browser = events.browserEntry(
          {entry: {level: "warning", source: "network", text: "404 not found",
                   url: "https://site.test/x", lineNumber: 0, networkRequestId: "77"}},
          {seq: 9, ts: 1700000000002});
        return {info, failure, browser};
        """
    )
    info = result["info"]
    assert info["kind"] == "console" and info["level"] == "info"
    assert info["source"] == "console-api" and info["seq"] == 7
    assert info["text"].startswith("hello 42 [1, 2] {hp: 3} Error: boom ")
    assert len(info["args"][5]) == 200
    assert (info["url"], info["line"], info["col"]) == ("https://site.test/app.js", 42, 8)
    assert info["stack"] == []

    assert result["failure"]["level"] == "error"
    assert result["failure"]["stack"][0] == {
        "fn": "run",
        "url": "https://site.test/app.js",
        "line": 42,
        "col": 8,
    }
    assert result["failure"]["frame"] == "S1"

    browser = result["browser"]
    assert (browser["kind"], browser["level"], browser["source"]) == ("browser", "warn", "network")
    assert browser["network_request_id"] == "77"


@requires_node
def test_exception_and_navigation_entries() -> None:
    result = _node_eval(
        """
        const thrown = events.exceptionEntry({exceptionDetails: {
          text: "Uncaught",
          exception: {description: "TypeError: hero is undefined\\n    at run (app.js:2:3)"},
          url: "https://site.test/app.js", lineNumber: 1, columnNumber: 2,
          stackTrace: {callFrames: [{functionName: "run", url: "https://site.test/app.js",
            lineNumber: 1, columnNumber: 2}]},
        }}, {seq: 3, ts: 5});
        const moved = events.navigationEntry("https://site.test/level2", {seq: 4, ts: 6});
        return {thrown, moved};
        """
    )
    thrown = result["thrown"]
    assert (thrown["kind"], thrown["level"], thrown["source"]) == ("exception", "error", "javascript")
    assert thrown["text"].startswith("TypeError: hero is undefined")
    assert (thrown["line"], thrown["col"]) == (2, 3)
    assert len(thrown["stack"]) == 1
    assert result["moved"]["kind"] == "navigation"
    assert result["moved"]["text"] == "→ https://site.test/level2"


@requires_node
def test_network_row_is_stitched_from_four_cdp_events() -> None:
    result = _node_eval(
        """
        const buffer = events.createBuffer(1000);
        const start = {requestId: "7", request: {method: "POST", url: "https://api.test/v1"},
          type: "XHR", initiator: {type: "script"}, documentURL: "https://api.test/",
          timestamp: 100, wallTime: 1700000000, frameId: "F1"};
        events.trackPending(buffer, events.networkRow(start, {ts: 1700000000000}));
        events.applyResponse(buffer.pending.get("7"), {response: {status: 201,
          mimeType: "application/json", remoteIPAddress: "1.2.3.4", remotePort: 443,
          fromDiskCache: false, headers: {"x-trace": "abc"}}}, false);
        const done = events.applyFinished(buffer.pending.get("7"),
          {encodedDataLength: 2048, timestamp: 100.25});
        buffer.pending.delete("7");
        events.pushEntry(buffer, "network", done);

        const second = {requestId: "8", request: {method: "GET", url: "https://api.test/img.png"},
          type: "Image", timestamp: 200, wallTime: 1700000001};
        events.trackPending(buffer, events.networkRow(second, {ts: 1700000001000}));
        const failed = events.applyFailed(buffer.pending.get("8"),
          {errorText: "net::ERR_BLOCKED_BY_CLIENT", canceled: false,
           blockedReason: "inspector", timestamp: 200.1});
        buffer.pending.delete("8");
        events.pushEntry(buffer, "network", failed);

        const withHeaders = events.networkRow(start, {ts: 1});
        events.applyResponse(withHeaders, {response: {status: 200, headers: {"x-trace": "abc"}}}, true);
        return {rows: buffer.network, headers: withHeaders.headers, pending: buffer.pending.size};
        """
    )
    ok, failed = result["rows"]
    assert ok == {
        "seq": 1,
        "kind": "network",
        "level": "info",
        "id": "7",
        "ts": 1700000000000,
        "method": "POST",
        "url": "https://api.test/v1",
        "type": "XHR",
        "initiator": "script",
        "doc": "https://api.test/",
        "frame": "F1",
        "status": 201,
        "mime": "application/json",
        "from_cache": False,
        "remote": "1.2.3.4:443",
        "size": 2048,
        "ms": 250,
        "done": True,
    }
    assert "headers" not in ok
    assert failed["failed"] is True and failed["level"] == "error"
    assert failed["error"] == "net::ERR_BLOCKED_BY_CLIENT"
    assert failed["blocked_reason"] == "inspector"
    assert result["headers"] == {"x-trace": "abc"}
    assert result["pending"] == 0


@requires_node
def test_events_get_filters_inside_the_extension() -> None:
    result = _node_eval(
        """
        const buffer = events.createBuffer(1000);
        const push = (type, text) => events.pushEntry(buffer, "console",
          events.consoleEntry({type, args: [{value: text}]},
            {seq: events.nextSeq(buffer), ts: 1}));
        push("log", "boot ok");
        push("warning", "slow frame");
        push("error", "TypeError: boom");
        const row = events.networkRow({requestId: "9", type: "XHR",
          request: {method: "GET", url: "https://api.test/items"}, timestamp: 1}, {ts: 2});
        events.applyResponse(row, {response: {status: 500, mimeType: "application/json"}});
        events.pushEntry(buffer, "network",
          events.applyFinished(row, {encodedDataLength: 10, timestamp: 1.5}));
        const seqs = query => events.collectEvents(buffer, query).entries.map(entry => entry.seq);
        return {
          all: seqs({}),
          warn_plus: seqs({level: "warn"}),
          exact_level: seqs({level: ["error"]}),
          contains: seqs({contains: "BOOM"}),
          only_errors: seqs({only_errors: true}),
          since: seqs({since_seq: 2}),
          network_only: seqs({kinds: ["network"]}),
          typed: seqs({types: ["xhr"]}),
          url_pattern: seqs({url_pattern: "api\\\\.test"}),
          limited: events.collectEvents(buffer, {limit: 2}),
          drained: events.collectEvents(buffer, {}),
        };
        """
    )
    assert result["all"] == [1, 2, 3, 4]
    assert result["warn_plus"] == [2, 3, 4]
    assert result["exact_level"] == [3, 4]
    assert result["contains"] == [3]
    assert result["only_errors"] == [3, 4]
    assert result["since"] == [3, 4]
    assert result["network_only"] == [4]
    assert result["typed"] == [4]
    assert result["url_pattern"] == [4]
    assert [entry["seq"] for entry in result["limited"]["entries"]] == [1, 2]
    assert result["limited"]["truncated"] is True
    assert result["limited"]["next_seq"] == 2
    assert result["drained"]["truncated"] is False
    assert result["drained"]["next_seq"] == 4
    assert result["drained"]["dropped"] == {"console": 0, "network": 0}
    assert result["drained"]["started_at"] == 1000


@requires_node
def test_ring_buffer_drops_the_oldest_entries_and_counts_them() -> None:
    result = _node_eval(
        """
        const buffer = events.createBuffer(1);
        for (let index = 0; index < 620; index += 1) {
          events.pushEntry(buffer, "console", events.consoleEntry(
            {type: "log", args: [{value: `message ${index}`}]},
            {seq: events.nextSeq(buffer), ts: index}));
        }
        const bulky = events.createBuffer(1);
        const wide = Array.from({length: 12}, () => ({value: "y".repeat(300)}));
        for (let index = 0; index < 300; index += 1) {
          events.pushEntry(bulky, "console",
            events.consoleEntry({type: "log", args: wide},
              {seq: events.nextSeq(bulky), ts: index}));
        }
        const cleared = events.clearBuffer(buffer, ["console"]);
        return {
          bulky_kept: bulky.console.length,
          bulky_dropped: bulky.dropped.console,
          bulky_bytes: bulky.bytes.console,
          cleared,
          after_clear: {entries: buffer.console.length, dropped: buffer.dropped.console,
                        seq: buffer.seq},
        };
        """
    )
    assert result["bulky_kept"] < 400 and result["bulky_dropped"] > 0
    assert result["bulky_bytes"] <= 512 * 1024
    assert result["cleared"] == ["console"]
    # events.clear keeps the sequence counter so since_seq stays monotonic.
    assert result["after_clear"] == {"entries": 0, "dropped": 0, "seq": 620}


@requires_node
def test_ring_buffer_keeps_the_newest_five_hundred_records() -> None:
    result = _node_eval(
        """
        const buffer = events.createBuffer(1);
        for (let index = 0; index < 620; index += 1) {
          events.pushEntry(buffer, "console", events.consoleEntry(
            {type: "log", args: [{value: `message ${index}`}]},
            {seq: events.nextSeq(buffer), ts: index}));
        }
        return {
          kept: buffer.console.length,
          dropped: buffer.dropped.console,
          first_seq: buffer.console[0].seq,
          last_seq: buffer.console[buffer.console.length - 1].seq,
          visible: events.collectEvents(buffer, {since_seq: 0, limit: 2000}).entries.length,
        };
        """
    )
    assert result == {
        "kept": 500,
        "dropped": 120,
        "first_seq": 121,
        "last_seq": 620,
        "visible": 500,
    }


@requires_node
def test_events_get_replays_when_the_worker_restarted_the_counter() -> None:
    result = _node_eval(
        """
        const buffer = events.createBuffer(1);
        events.pushEntry(buffer, "console", events.consoleEntry(
          {type: "log", args: [{value: "after restart"}]},
          {seq: events.nextSeq(buffer), ts: 1}));
        return events.collectEvents(buffer, {since_seq: 900});
        """
    )
    assert result["reset"] is True
    assert [entry["text"] for entry in result["entries"]] == ["after restart"]
    assert result["next_seq"] == 1


@requires_node
def test_legacy_console_shape_and_frame_url_matching() -> None:
    result = _node_eval(
        """
        const buffer = events.createBuffer(1);
        events.pushEntry(buffer, "console", events.consoleEntry(
          {type: "error", args: [{value: "boom"}]}, {seq: events.nextSeq(buffer), ts: 99}));
        events.pushEntry(buffer, "console", events.consoleEntry(
          {type: "warning", args: [{value: "slow"}]}, {seq: events.nextSeq(buffer), ts: 100}));
        return {
          legacy: events.legacyConsole(buffer),
          same: events.sameFrameUrl("https://a.test/game?x=1#top", "https://a.test/game?x=2"),
          other: events.sameFrameUrl("https://a.test/game", "https://a.test/other"),
          textual: [events.isTextualMime("application/json"), events.isTextualMime("image/png")],
        };
        """
    )
    assert result["legacy"] == [
        {"level": "SEVERE", "message": "boom", "timestamp": 99},
        {"level": "WARNING", "message": "slow", "timestamp": 100},
    ]
    assert result["same"] is True and result["other"] is False
    assert result["textual"] == [True, False]


def test_auto_prefers_current_chrome_and_headless_forces_temporary(monkeypatch) -> None:
    class ConnectedBridge:
        @staticmethod
        def wait_connected(timeout: float) -> bool:
            return True

    monkeypatch.setattr(browser_tools, "get_chrome_bridge", lambda: ConnectedBridge())
    assert browser_tools._resolve_profile_mode("auto", None) == "current"
    assert browser_tools._resolve_profile_mode("auto", True) == "temporary"


# --- the companion forwards only what the server actually uses ---------------

EXTENSION_DIR = Path(__file__).resolve().parents[1] / "chrome-extension"

# Methods the server never sends: these names appear in the Python sources
# because a captured DevTools *event* is parsed under them. Classifying each new
# name deliberately is the point - a method that turns up here uncategorised
# fails the test below rather than silently gaining access to the tab.
RECEIVED_CDP_EVENTS = frozenset(
    {
        "Network.loadingFailed",
        "Network.loadingFinished",
        "Network.requestWillBeSent",
        "Network.responseReceived",
    }
)

# Methods sent only to a browser this server launched (Selenium/chromedriver),
# never through the companion - each with the reason it cannot reach the user's
# Chrome. A name used on a path that can run in profile_mode="current" does not
# belong here: it belongs in ALLOWED_CDP_METHODS.
OWNED_BROWSER_ONLY_CDP_METHODS = {
    "Browser.grantPermissions": "sessions/context.py: context overrides are refused on current/attach",
    "Browser.setDownloadBehavior": "page_guards.setup_owned: downloads rerouted only in owned browsers",
    "Page.setDownloadBehavior": "page_guards.setup_owned: the fallback of the line above",
    "Storage.clearCookies": "actions/cookie_scope.py: browser-wide clearing is limited to owned profiles",
    "Target.getTargets": ("sessions/windows.py: window handles of server-launched Selenium browsers only; "
                          "tab_actions gates every call on windows.uses_windows (never the companion)"),
}

# Every DevTools domain, so a method of a domain nobody expected is still seen.
CDP_DOMAINS = (
    "Accessibility|Animation|Audits|Autofill|BackgroundService|Browser|CSS|CacheStorage|Cast|"
    "DOM|DOMDebugger|DOMSnapshot|DOMStorage|Database|Debugger|DeviceAccess|DeviceOrientation|"
    "Emulation|EventBreakpoints|Extensions|FedCm|Fetch|FileSystem|HeadlessExperimental|"
    "HeapProfiler|IO|IndexedDB|Input|Inspector|LayerTree|Log|Media|Memory|Network|Overlay|"
    "PWA|Page|Performance|PerformanceTimeline|Preload|Profiler|Runtime|Schema|Security|"
    "ServiceWorker|Storage|SystemInfo|Target|Tethering|Tracing|WebAudio|WebAuthn"
)
_CDP_NAME = re.compile(rf'"(({CDP_DOMAINS})\.[a-z][A-Za-z]*)"')


def _allowed_cdp_methods() -> set[str]:
    """The allowlist the companion enforces, read from the extension itself."""
    source = (EXTENSION_DIR / "service-worker.js").read_text(encoding="utf-8")
    block = re.search(
        r"export const ALLOWED_CDP_METHODS = new Set\(\[(.*?)\]\)", source, re.S
    )
    assert block, "service-worker.js no longer declares ALLOWED_CDP_METHODS"
    return set(re.findall(r'"([^"]+)"', block.group(1)))


def _cdp_names_in(paths) -> set[str]:
    found: set[str] = set()
    for path in paths:
        found |= {match[0] for match in _CDP_NAME.findall(Path(path).read_text(encoding="utf-8"))}
    return found


def _cdp_names_in_python() -> set[str]:
    """Every DevTools method name written anywhere in the package, not a chosen few.

    Scanning four files let modules added since (page_guards, frame_health,
    sessions/context) send methods nobody had classified.
    """
    root = Path(__file__).resolve().parents[1] / "web_search_neo"
    return _cdp_names_in(sorted(root.rglob("*.py")))


def test_the_scanner_sees_a_planted_method_in_any_module(tmp_path) -> None:
    planted = tmp_path / "new_module.py"
    planted.write_text('driver.execute_cdp_cmd("Browser.close", {})\n'
                       'driver.execute_cdp_cmd("Tracing.start", {})\n', encoding="utf-8")
    found = _cdp_names_in([planted])
    assert found == {"Browser.close", "Tracing.start"}
    assert found - _allowed_cdp_methods() - RECEIVED_CDP_EVENTS - set(OWNED_BROWSER_ONLY_CDP_METHODS)


def test_the_companion_allows_exactly_the_methods_the_server_sends() -> None:
    """The allowlist and the call sites cannot drift apart unnoticed.

    Every DevTools name in the bridge-driving modules must be either a method the
    companion forwards or a captured event the server only reads. A new name is
    therefore a decision somebody has to write down, instead of a capability that
    appears in a released extension because nobody looked.
    """
    allowed = _allowed_cdp_methods()
    owned_only = set(OWNED_BROWSER_ONLY_CDP_METHODS)
    used = _cdp_names_in_python()
    explicit_foreground = {"Page.bringToFront"}
    unclassified = used - allowed - RECEIVED_CDP_EVENTS - owned_only - explicit_foreground
    assert not unclassified, (
        f"DevTools method(s) {sorted(unclassified)} are used by the server but the "
        "companion would refuse them. Add each to ALLOWED_CDP_METHODS in "
        "chrome-extension/service-worker.js, to RECEIVED_CDP_EVENTS here if it "
        "is an event the server only reads, or to OWNED_BROWSER_ONLY_CDP_METHODS with "
        "the reason it can never reach the user's Chrome."
    )
    # An allowlist that outgrows its call sites is the same failure in reverse:
    # a capability kept open for nothing.
    assert not allowed & RECEIVED_CDP_EVENTS
    assert not allowed & owned_only
    assert not allowed & explicit_foreground
    assert owned_only <= used, "an owned-browser-only entry no longer used: drop it"


@requires_node
def test_an_authenticated_peer_cannot_reach_the_whole_devtools_protocol() -> None:
    """The peer knows a machine-local secret; that is not the same as trust.

    The companion used to forward whatever method arrived, so anything running as
    this user held the entire DevTools protocol over any tab the agent had -
    including domains the MCP contract never exposes.
    """
    outcome = _node_worker_eval(
        _WORKER_READY
        + _VERIFIED_SOCKET
        + """
        const socket = await openSocket();
        const allowed = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: "1"}});
        const refused = await ask(socket, "cdp.send",
          {tabId: 7, method: "Browser.setDownloadBehavior", params: {}});
        const internal = await ask(socket, "cdp.send",
          {tabId: 7, method: "Target.attachToTarget", params: {}});
        return {allowed, refused, internal, size: worker.ALLOWED_CDP_METHODS.size};
        """
    )
    assert answer_error(outcome["allowed"]) is None
    assert "Refused DevTools method 'Browser.setDownloadBehavior'" in answer_error(
        outcome["refused"]
    )
    # Target.* is how the extension reaches a cross-origin frame on its own. It
    # stays internal: a peer may benefit from it and can never ask for it.
    assert "Refused DevTools method 'Target.attachToTarget'" in answer_error(
        outcome["internal"]
    )
    assert outcome["size"] == len(_allowed_cdp_methods())


def test_the_refusal_guards_the_command_and_not_the_extensions_own_calls() -> None:
    source = (EXTENSION_DIR / "service-worker.js").read_text(encoding="utf-8")
    command = source.index('async "cdp.send"(params)')
    body = source[command : command + 900]
    assert "ALLOWED_CDP_METHODS.has(method)" in body
    # cdpSend is the extension's own path to a frame or a target; guarding it
    # there would break resolveFrame instead of the peer.
    helper = source.index("async function cdpSend(")
    assert "ALLOWED_CDP_METHODS" not in source[helper : helper + 400]
    assert "Target.attachToTarget" not in _allowed_cdp_methods()


@requires_node
def test_presence_switch_stubs_the_in_page_signals() -> None:
    """The popup switch governs the user's own Chrome, no server involved.

    With agent presence off, the install, the pings and any other
    __wsnPresence-carrying evaluate never reach the debugger: the worker
    answers in the shape each call expects, because the server treats presence
    as decoration and swallows the stand-in. Real work on the same commands
    still goes through.
    """
    outcome = _node_worker_eval(
        _WORKER_READY
        + _VERIFIED_SOCKET
        + """
        const socket = await openSocket();
        const calls = [];
        chrome.debugger.sendCommand = async (...args) => { calls.push(args); return {}; };
        const INSTALL = "(() => { window.__wsnPresence = {version: 5}; })()";
        const PING = "const presence = window.__wsnPresence; presence.note({}); return true;";
        const initial = await globalThis.__message({type: "companion.status"});
        const installOn = await ask(socket, "cdp.send",
          {tabId: 7, method: "Page.addScriptToEvaluateOnNewDocument", params: {source: INSTALL}});
        const plainOn = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: "1+1"}});
        const throughOn = calls.length;
        const off = await globalThis.__message({type: "companion.setPresence", presence: false});
        const sweep = calls.slice(throughOn);
        const storedOff = globalThis.__local().companion_presence;
        calls.length = 0;
        const installOff = await ask(socket, "cdp.send",
          {tabId: 7, method: "Page.addScriptToEvaluateOnNewDocument", params: {source: INSTALL}});
        const pingOff = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: PING}});
        const plainOff = await ask(socket, "cdp.send",
          {tabId: 7, method: "Runtime.evaluate", params: {expression: "1+1"}});
        const evaluatedOff = calls
          .filter(args => args[1] === "Runtime.evaluate")
          .map(args => args[2].expression);
        const on = await globalThis.__message({type: "companion.setPresence", presence: true});
        return {initialPresence: initial.presence, installOn, plainOn, throughOn,
          offPresence: off.presence, storedOff,
          sweep: sweep.map(args => [args[1], args[2].expression]),
          installOff, pingOff, plainOff, evaluatedOff,
          onPresence: on.presence, stored: globalThis.__local().companion_presence};
        """
    )
    assert outcome["initialPresence"] is True, "presence is on unless turned off"
    assert answer_error(outcome["installOn"]) is None
    assert answer_error(outcome["plainOn"]) is None
    assert outcome["throughOn"] > 0, "with presence on, setup reaches the debugger"
    assert outcome["offPresence"] is False
    assert outcome["storedOff"] is False
    # Flipping the switch mid-session takes already-painted tabs down now:
    # one restore evaluate per attached tab, nothing else.
    assert len(outcome["sweep"]) == 1
    assert outcome["sweep"][0][0] == "Runtime.evaluate"
    assert "__wsnPresence" in outcome["sweep"][0][1]
    assert "restore" in outcome["sweep"][0][1]
    assert answer_error(outcome["installOff"]) is None
    assert outcome["installOff"]["result"] == {"identifier": "wsn-presence-off"}
    assert answer_error(outcome["pingOff"]) is None
    assert outcome["pingOff"]["result"] == {"result": {"type": "boolean", "value": True}}
    assert answer_error(outcome["plainOff"]) is None
    assert outcome["evaluatedOff"] == ["1+1"], "only real work reached the debugger"
    assert outcome["onPresence"] is True
    assert outcome["stored"] is True


@requires_node
def test_presence_storage_failure_preserves_state_and_allows_retry() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY
        + _VERIFIED_SOCKET
        + """
        const socket = await openSocket();
        await ask(socket, "cdp.send", {
          tabId: 7, method: "Runtime.evaluate", params: {expression: "1+1"}
        });
        const calls = [];
        chrome.debugger.sendCommand = async (...args) => { calls.push(args); return {}; };
        const originalSet = chrome.storage.local.set;
        chrome.storage.local.set = async () => { throw new Error("Storage unavailable"); };
        const failed = await globalThis.__message({type: "companion.setPresence", presence: false});
        const afterFailure = await globalThis.__message({type: "companion.status"});
        const failureCalls = calls.length;
        chrome.storage.local.set = originalSet;
        const retried = await globalThis.__message({type: "companion.setPresence", presence: false});
        return {failed, afterFailure: afterFailure.presence, failureCalls,
          retried: retried.presence, stored: globalThis.__local().companion_presence,
          restored: calls.filter(args => args[1] === "Runtime.evaluate"
            && args[2].expression.includes("presence.restore")).length};
        """
    )
    assert "Storage unavailable" in outcome["failed"]["error"]
    assert outcome["afterFailure"] is True
    assert outcome["failureCalls"] == 0
    assert outcome["retried"] is False
    assert outcome["stored"] is False
    assert outcome["restored"] == 1


@requires_node
def test_presence_stays_off_across_a_worker_restart() -> None:
    outcome = _node_worker_eval(
        """
        await globalThis.__sleep(50);
        const status = await globalThis.__message({type: "companion.status"});
        return {presence: status.presence};
        """,
        prelude=(
            "globalThis.__seedLocal({companion_presence: false});\n"
            f"globalThis.__setToken('export const BRIDGE_TOKEN = \"{TEST_TOKEN}\";');"
        ),
    )
    assert outcome == {"presence": False}


def test_the_presence_guard_sits_beside_the_method_allowlist() -> None:
    source = (EXTENSION_DIR / "service-worker.js").read_text(encoding="utf-8")
    command = source.index('async "cdp.send"(params)')
    assert "presenceStandIn" in source[command : command + 1400]
    # cdpSend stays the extension's own unguarded path: resolveFrame evaluates
    # page scripts that must never be mistaken for presence signals.
    helper = source.index("async function cdpSend(")
    assert "presenceStandIn" not in source[helper : helper + 400]


@requires_node
def test_a_stored_bridge_port_is_what_the_companion_dials() -> None:
    # The port used to live in one source line, so moving the server off 8765
    # meant editing an installed extension by hand.
    outcome = _node_worker_eval(
        """
        await globalThis.__waitFor(() => globalThis.__sockets.length, "the first socket");
        return {
          url: globalThis.__sockets[0].url,
          status: await globalThis.__message({type: "companion.status"}),
        };
        """,
        prelude=(
            "globalThis.__seedLocal({companion_bridge_port: 9310});\n"
            f"globalThis.__setToken('export const BRIDGE_TOKEN = \"{TEST_TOKEN}\";');"
        ),
    )
    assert outcome["url"] == "ws://127.0.0.1:9310"
    assert outcome["status"]["bridge_port"] == 9310
    assert outcome["status"]["default_bridge_port"] == 8765
    assert outcome["status"]["bridge_url"] == "ws://127.0.0.1:9310"


@requires_node
def test_changing_the_port_reconnects_and_survives_the_worker() -> None:
    outcome = _node_worker_eval(
        """
        await globalThis.__waitFor(() => globalThis.__sockets.length, "the first socket");
        const changed = await globalThis.__message({
          type: "companion.setBridgePort", port: "9420",
        });
        await globalThis.__waitFor(() => globalThis.__sockets.length > 1, "the new socket");
        // The router answers a failure as {error}; it never rejects, which is
        // exactly what the popup reads and turns into a message.
        const bad = await globalThis.__message({type: "companion.setBridgePort", port: 80});
        const refused = bad && bad.error ? String(bad.error) : null;
        return {
          changed: changed.bridge_port,
          urls: globalThis.__sockets.map(item => item.url),
          stored: globalThis.__local().companion_bridge_port,
          refused,
          afterRefusal: (await globalThis.__message({type: "companion.status"})).bridge_port,
        };
        """,
        prelude=f"globalThis.__setToken('export const BRIDGE_TOKEN = \"{TEST_TOKEN}\";');",
    )
    assert outcome["changed"] == 9420
    assert outcome["urls"][0] == "ws://127.0.0.1:8765"
    assert outcome["urls"][-1] == "ws://127.0.0.1:9420"
    # Written down, so the next worker Chrome starts dials the same server.
    assert outcome["stored"] == 9420
    # A privileged port is refused outright rather than failing inside a
    # connect nobody is watching, and the working setting is left alone.
    assert "between 1024 and 65535" in outcome["refused"]
    assert outcome["afterRefusal"] == 9420


def test_the_companion_manifest_matches_the_server_version() -> None:
    # setup_current_chrome compares the two and reloads a companion that is
    # older, so a manifest left behind by a release makes every session start
    # with a self-update that changes nothing.
    manifest = json.loads((EXTENSION_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == main.__version__


def test_the_popup_and_its_script_describe_the_same_page() -> None:
    """A popup is not covered by any other test, and it fails silently.

    ``querySelector`` returns null for an id that was renamed, and the popup then
    throws on load with an empty panel and nothing in the log a user would find.
    """
    markup = (EXTENSION_DIR / "popup.html").read_text(encoding="utf-8")
    # The Computers tab has its own script; both describe the one page.
    script = "\n".join(
        (EXTENSION_DIR / name).read_text(encoding="utf-8")
        for name in re.findall(r'<script src="([a-z-]+\.js)"', markup)
    )
    assert "popup.js" in markup and "popup-computers.js" in markup
    styles = (EXTENSION_DIR / "popup.css").read_text(encoding="utf-8")

    ids = set(re.findall(r'id="([^"]+)"', markup))
    referenced = set(re.findall(r'querySelector\("#([^"]+)"\)', script))
    assert not referenced - ids, (
        f"popup.js reads element(s) {sorted(referenced - ids)} that popup.html does not "
        "define; the popup would throw on load."
    )

    used_classes = {
        name for group in re.findall(r'class="([^"]+)"', markup) for name in group.split()
    }
    # Rows the script builds at run time (the agent tab list) count as used.
    used_classes |= set(re.findall(r'className = "([a-z-]+)"', script))
    styled = set(re.findall(r"\.([a-z-]+)\s*[{,]", styles))
    assert not styled - used_classes, (
        f"popup.css styles class(es) {sorted(styled - used_classes)} that no element uses."
    )


def test_supervisor_restores_a_dropped_link(monkeypatch):
    """Связь восстанавливается сама, без запроса от инструмента.

    Раньше клиент ждал следующего вызова: после перезапуска Chrome или ухода
    демона он просто сидел отключённым, и за переподключение платил тот вызов,
    который случайно пришёл первым.
    """
    bridge = chrome_bridge.ChromeBridge(spawn=False)
    bridge._supervise_every = 0.01
    calls = []

    def fake_start():
        calls.append(time.monotonic())
        if len(calls) >= 3:
            bridge._closing = True

    monkeypatch.setattr(bridge, "start", fake_start)
    bridge._ensure_supervisor()
    deadline = time.monotonic() + 2.0
    while len(calls) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    bridge._closing = True
    bridge._wake.set()
    assert len(calls) >= 3, "супервизор должен пробовать снова, пока связи нет"


def test_supervisor_leaves_a_live_link_alone(monkeypatch):
    """Пока связь есть, супервизор не дёргает start."""
    bridge = chrome_bridge.ChromeBridge(spawn=False)
    bridge._supervise_every = 0.01
    bridge._connected.set()
    calls = []
    monkeypatch.setattr(bridge, "start", lambda: calls.append(1))
    bridge._ensure_supervisor()
    time.sleep(0.15)
    bridge._closing = True
    bridge._wake.set()
    assert calls == [], "у живой связи переподключать нечего"


def test_supervisor_can_be_switched_off():
    bridge = chrome_bridge.ChromeBridge(spawn=False)
    bridge._supervise_every = 0
    bridge._ensure_supervisor()
    assert bridge._supervisor is None


@requires_node
def test_requests_that_never_finish_are_listed_as_pending_entries() -> None:
    """A 5xx whose body nobody read and a POST in flight used to be invisible."""
    result = _node_eval(
        """
        const buffer = events.createBuffer(1000);
        events.trackPending(buffer, events.networkRow({requestId: "1",
          request: {method: "GET", url: "https://api.test/fail"}, type: "Fetch",
          timestamp: 1, wallTime: 1700000000}, {ts: 1700000000000}));
        events.applyResponse(buffer.pending.get("1"), {response: {status: 503}}, false);
        events.trackPending(buffer, events.networkRow({requestId: "2",
          request: {method: "POST", url: "https://api.test/beacon"}, type: "Ping",
          timestamp: 2, wallTime: 1700000001}, {ts: 1700000001000}));
        return {
          all: events.collectEvents(buffer, {kinds: ["network"]}),
          errors: events.collectEvents(buffer, {kinds: ["network"], only_errors: true}),
          without: events.collectEvents(buffer, {kinds: ["network"], include_pending: false}),
          console: events.collectEvents(buffer, {kinds: ["console"]}),
        };
        """
    )
    pending = result["all"]["pending_entries"]
    assert [(row["id"], row["state"], row["done"]) for row in pending] == [
        ("1", "headers", False), ("2", "sent", False)]
    assert pending[0]["level"] == "error" and pending[0]["text"] == "GET 503 https://api.test/fail"
    assert [row["id"] for row in result["errors"]["pending_entries"]] == ["1"]
    assert result["without"]["pending_entries"] == []
    assert result["console"]["pending_entries"] == []
    assert result["all"]["entries"] == []  # no seq was spent on them
