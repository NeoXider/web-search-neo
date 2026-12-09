from __future__ import annotations

import atexit
import shutil
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlparse

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[1]


if os.name == "nt":
    import _winapi

    _CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    _CONSOLE_FLAGS = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10) | getattr(subprocess, "DETACHED_PROCESS", 0x8)
    _ORIGINAL_CREATE_PROCESS = _winapi.CreateProcess

    def _windowless_create_process(application, command, process_attrs, thread_attrs,
                                  inherit_handles, creation_flags, environment,
                                  directory, startup_info, /):
        # multiprocessing's Windows spawn bypasses Popen entirely. Cover the
        # native boundary, removing flags which make CREATE_NO_WINDOW ignored.
        flags = (creation_flags & ~_CONSOLE_FLAGS) | _CREATE_NO_WINDOW
        return _ORIGINAL_CREATE_PROCESS(application, command, process_attrs,
                                        thread_attrs, inherit_handles, flags,
                                        environment, directory, startup_info)

    _winapi.CreateProcess = _windowless_create_process
    _ORIGINAL_POPEN = subprocess.Popen

    class _WindowlessPopen(subprocess.Popen):
        # A subclass rather than a wrapper function: annotations like
        # ``subprocess.Popen[bytes]`` and isinstance checks keep working, and
        # the flag changes no behaviour, only the window.
        def __init__(self, *args, **kwargs):
            # A console-subsystem child of a detached run (an MCP client, an
            # agent harness, CI) gets its own visible console window: node.exe
            # behind every popup/worker test, python behind every CLI test.
            kwargs["creationflags"] = kwargs.get("creationflags", 0) | _CREATE_NO_WINDOW
            super().__init__(*args, **kwargs)

    subprocess.Popen = _WindowlessPopen  # type: ignore[assignment]


def pytest_addoption(parser):
    parser.addoption("--run-desktop-input", action="store_true", default=False,
                     help="Run tests that may capture the real desktop cursor")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-desktop-input"):
        return
    skip = pytest.mark.skip(reason="Desktop cursor capture requires --run-desktop-input")
    for item in items:
        if "desktop_input" in item.keywords:
            item.add_marker(skip)


FIXTURE_ROOT = (PROJECT_ROOT / "tests" / "fixtures").resolve()
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


# A test run must not leave a bridge daemon behind, and it must not walk into the
# one this machine's own Chrome companion is using: only the tests that mean it
# start a daemon, and the default port points where nobody is listening.
os.environ["WEB_SEARCH_NEO_BRIDGE_AUTOSPAWN"] = "0"
# Sharing is on by default, and a daemon under test that meets a fake companion
# would otherwise start a real LAN node process.
os.environ["WEB_SEARCH_NEO_NODE_AUTOSTART"] = "0"
os.environ.setdefault("WEB_SEARCH_NEO_BRIDGE_PORT", str(_unused_port()))
# Persistent (parked) session records are per user; a test run gets its own file
# so it never re-attaches to, or forgets, a tab the real companion parked.
_PARKED_DIR = tempfile.mkdtemp(prefix="wsn-parked-")
atexit.register(shutil.rmtree, _PARKED_DIR, ignore_errors=True)
os.environ["WEB_SEARCH_NEO_PARKED_SESSIONS_FILE"] = str(Path(_PARKED_DIR) / "parked_sessions.json")
os.environ["WEB_SEARCH_NEO_COMPANION_STATE_FILE"] = str(Path(_PARKED_DIR) / "companion_refresh.json")
# Owned browser profiles too: under the real %LOCALAPPDATA%\WebSearchNeo\profiles a
# test met markers written for the user's own registry ("Owned profile marker does
# not match its registry identity", 09.12.2026) - and could have touched them.
os.environ["WEB_SEARCH_NEO_PROFILE_ROOT"] = str(Path(_PARKED_DIR) / "profiles")


@dataclass
class RecordedRequest:
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class LocalSite:
    base_url: str
    requests: list[RecordedRequest] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, request: RecordedRequest) -> None:
        with self.lock:
            self.requests.append(request)


@pytest.fixture(scope="session")
def local_site() -> LocalSite:
    site = LocalSite(base_url="")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send_html(self, body: str, status: int = 200) -> None:
            payload = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _send_file(self, relative: str) -> None:
            candidate = (FIXTURE_ROOT / relative).resolve()
            if not candidate.is_file() or FIXTURE_ROOT not in candidate.parents:
                self._send_html("<html><body>fixture not found</body></html>", status=404)
                return
            payload = candidate.read_bytes()
            content_type = {
                ".html": "text/html; charset=utf-8",
                ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
            }.get(candidate.suffix, "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _send_redirect(self, location: str, status: int) -> None:
            self.send_response(status)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            parsed = urlparse(self.path)
            if parsed.path.startswith("/fixtures/"):
                self._send_file(parsed.path[len("/fixtures/") :])
                return
            if parsed.path == "/redirect-loop":
                self._send_redirect("/redirect-loop", 302)
                return
            if parsed.path == "/redirect":
                query = parse_qs(parsed.query)
                self._send_redirect(
                    query.get("to", ["/relative"])[0],
                    int(query.get("status", ["302"])[0]),
                )
                return
            if parsed.path == "/page":
                self._send_html(
                    """<!doctype html>
                    <html><head><title>Fixture page</title>
                    <style>.hidden { display: none; }</style>
                    <script>window.secret = 'script must not be returned';</script></head>
                    <body><h1>Local fixture</h1><p>Visible body text.</p>
                    <a href="/relative">Relative</a>
                    <a href="/relative">Duplicate</a>
                    <a href="https://example.test/absolute">Absolute</a>
                    <a href="mailto:test@example.test">Mail</a>
                    <noscript>hidden noscript</noscript></body></html>"""
                )
                return
            if parsed.path == "/slider-captcha":
                # A slider captcha the test can actually solve: a flat field with one
                # dark hole and the piece at the start of the track, drawn by the page
                # so the geometry is known exactly. It removes its own widget when a
                # mouseup lands about 174 px from its mousedown, which is the distance
                # a correct measurement has to produce.
                self._send_html(
                    """<!doctype html>
                    <html><head><title>Slider captcha fixture</title>
                    <style>
                      #tcaptcha_transform_dy { position: fixed; left: 20px; top: 20px;
                        width: 340px; height: 260px; background: #f4f4f4; }
                      .tencent-captcha-dy__slider-block { width: 300px; height: 40px;
                        background: #dddddd; }
                    </style></head>
                    <body><h1>Sign in</h1>
                    <div id="tcaptcha_transform_dy">
                      <canvas class="tencent-captcha-dy__bg-placeholder
                               tencent-captcha-dy__bg-placeholder--slider"
                              width="300" height="180"></canvas>
                      <div class="tencent-captcha-dy__slider-block"></div>
                    </div>
                    <p id="slider-state">waiting</p>
                    <script>
                    const canvas = document.querySelector('canvas');
                    const ctx = canvas.getContext('2d');
                    ctx.fillStyle = '#808080'; ctx.fillRect(0, 0, 300, 180);
                    ctx.fillStyle = '#080808'; ctx.fillRect(178, 30, 52, 56);
                    ctx.fillStyle = '#f6f6f6'; ctx.fillRect(4, 30, 52, 56);
                    let startX = null;
                    document.addEventListener('mousedown', (event) => { startX = event.clientX; });
                    document.addEventListener('mouseup', (event) => {
                      if (startX === null) return;
                      const distance = event.clientX - startX;
                      window.__drag = {startX: startX, endX: event.clientX, distance: distance};
                      if (Math.abs(distance - 174) <= 8) {
                        document.getElementById('tcaptcha_transform_dy').remove();
                        document.getElementById('slider-state').textContent = 'solved';
                      } else {
                        document.getElementById('slider-state').textContent = 'dragged ' + distance;
                      }
                      startX = null;
                    });
                    </script></body></html>"""
                )
                return
            if parsed.path == "/relative":
                self._send_html("<html><title>Relative</title><body>relative target</body></html>")
                return
            if parsed.path == "/boot-log":
                # Writes its whole console output while the document is parsing,
                # which is where a page that fails to start says what went wrong.
                marker = parse_qs(parsed.query).get("marker", ["boot"])[0]
                self._send_html(
                    f"""<!doctype html>
                    <html><head><title>Boot log {marker}</title><script>
                    console.log('boot-log-{marker}');
                    console.warn('boot-warn-{marker}');
                    console.error('boot-error-{marker}');
                    </script></head>
                    <body><p id="session-marker">{marker}</p></body></html>"""
                )
                return
            if parsed.path == "/form":
                marker = parse_qs(parsed.query).get("session", ["default"])[0]
                self._send_html(
                    f"""<!doctype html>
                    <html><head><title>Form {marker}</title></head><body>
                    <a id="fixture-link" href="/relative">Fixture link</a>
                    <p id="session-marker">{marker}</p>
                    <p id="click-state">not clicked</p>
                    <button id="action-button" type="button"
                      onclick="document.getElementById('click-state').textContent='clicked'">
                      Run action
                    </button>
                    <form id="application" action="/submit" method="post"
                          enctype="multipart/form-data">
                      <label for="candidate-name">Candidate name</label>
                      <input id="candidate-name" name="candidate_name" required>
                      <label for="cover-letter">Cover letter</label>
                      <textarea id="cover-letter" name="cover_letter"></textarea>
                      <label for="role">Role</label>
                      <select id="role" name="role">
                        <option value="python">Python</option>
                        <option value="unity">Unity Developer</option>
                      </select>
                      <label><input id="remote" name="remote" type="checkbox">Remote</label>
                      <label for="resume">Resume</label>
                      <input id="resume" name="resume" type="file">
                      <button id="submit-button" type="submit">Apply</button>
                    </form></body></html>"""
                )
                return
            if parsed.path == "/game":
                self._send_html(
                    """<!doctype html>
                    <html><head><title>Canvas game fixture</title></head><body>
                    <canvas id="game-canvas" tabindex="0" width="640" height="360"
                      style="display:block;width:640px;height:360px"></canvas>
                    <script>
                    const canvas = document.getElementById('game-canvas');
                    const context = canvas.getContext('2d');
                    context.fillStyle = '#0b1739'; context.fillRect(0, 0, 640, 360);
                    window.gameEvents = [];
                    for (const name of ['pointerdown', 'pointerup', 'pointermove']) {
                      canvas.addEventListener(name, event => window.gameEvents.push({
                        type: name, x: Math.round(event.offsetX), y: Math.round(event.offsetY),
                        frame: window.frameCount
                      }));
                    }
                    for (const name of ['keydown', 'keyup']) {
                      document.addEventListener(name, event => window.gameEvents.push({
                        type: name, key: event.key, code: event.code,
                        frame: window.frameCount
                      }), true);
                    }
                    window.frameCount = 0;
                    const cachedRequestAnimationFrame = window.requestAnimationFrame;
                    function animate() { window.frameCount += 1; cachedRequestAnimationFrame(animate); }
                    cachedRequestAnimationFrame(animate);
                    </script></body></html>"""
                )
                return
            if parsed.path == "/slow":
                delay = min(float(parse_qs(parsed.query).get("delay", ["0"])[0]), 1.0)
                time.sleep(max(delay, 0.0))
                marker = parse_qs(parsed.query).get("session", ["unknown"])[0]
                self._send_html(
                    f"<html><head><title>Slow {marker}</title></head>"
                    f"<body><p id='session-marker'>{marker}</p></body></html>"
                )
                return
            if parsed.path == "/error":
                self._send_html("<html><body>intentional error</body></html>", status=503)
                return
            self._send_html("<html><body>not found</body></html>", status=404)

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length)
            site.record(
                RecordedRequest(
                    path=self.path,
                    headers={key: value for key, value in self.headers.items()},
                    body=body,
                )
            )
            self._send_html(
                "<html><head><title>Submitted</title></head>"
                "<body><h1 id='result'>Application submitted</h1></body></html>"
            )

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    site.base_url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield site
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture(autouse=True)
def clean_browser_sessions():
    """Never leak Chrome processes or session state between tests."""
    try:
        from web_search_neo import browser_tools
    except ImportError:
        yield
        return
    # scope="all" on purpose: close_all now defaults to "mine", and a test that
    # labelled its sessions would otherwise leak them into the next test.
    browser_tools.close_all_sessions(scope="all")
    yield
    browser_tools.close_all_sessions(scope="all")
