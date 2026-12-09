"""Client of the bridge daemon, and the WebDriver-compatible adapter above it.

The listener that the Chrome companion dials lives in its own process now (see
``bridge_daemon``), so what this module holds is a client of it: ``start()``
means "make sure a daemon is reachable, spawning one if it is not", and
``request()`` is relayed through that daemon to the extension. The public surface
is unchanged, because ``browser_tools`` calls it from everywhere.
"""

from __future__ import annotations

import atexit
import base64
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import socket
import threading
import time
from typing import Any
import uuid

from selenium.common.exceptions import NoSuchElementException, TimeoutException, WebDriverException

from web_search_neo import bridge_auth
from web_search_neo import bridge_daemon
from web_search_neo import bridge_handshake
from web_search_neo.bridge_attach import AttachWait, attach_debugger
from web_search_neo.chrome_availability import chrome_running, unavailable
from web_search_neo.bridge_patience import Patience, patient
from web_search_neo.cdp import element_handles
from web_search_neo.bridge_daemon import (
    CHROME_EXTENSION_ID,
    DEFAULT_HOST,
    MAX_FRAME_BYTES,
    PROTOCOL,
    TOKEN_MISMATCH_REASON,
    close_quietly,
)
from web_search_neo.key_table import cdp_key_event
from web_search_neo.process_probe import popen_detached


# The tab group the agent's pages land in. It carries the project's mascot so a
# user glancing at a crowded window can tell at once which tabs are not theirs.
DEFAULT_TAB_GROUP = "🟢 AI"

class ChromeBridgeError(RuntimeError):
    """Raised when the companion extension isn't connected or rejects a command."""


class ChromeBridgeUnavailable(ChromeBridgeError):
    """Raised when the question never reached the companion at all.

    The distinction is the whole point of the class: an answer is evidence about
    the browser, and a transport failure is evidence about the link. A command
    that was refused by name ("No tab with id 42") says the tab is gone; a
    command that could not be sent - no companion connected, the link dropped
    between the check and the send, the daemon stopped mid-flight - says only
    that nobody was listening, and a caller that reads the second as the first
    condemns every live tab the moment Chrome's service worker blinks.

    It subclasses :class:`ChromeBridgeError` so that every existing
    ``except ChromeBridgeError`` keeps catching it; only a caller that has to
    tell the two apart needs to name it.
    """


LOGGER = logging.getLogger("web_search_neo.bridge")
PACKAGE_DIR = Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent
DAEMON_ENTRY = PACKAGE_DIR / "main.py"
DAEMON_MODULE = "web_search_neo.main"
_IS_WINDOWS = os.name == "nt"

# Two daemons of the wrong version in a row means another checkout is fighting us
# over the port, and replacing each other forever would be worse than saying so.
MAX_DAEMON_REPLACEMENTS = 2

# How long a version conflict is believed before the port is looked at again. The
# conflict is a statement about two processes, and the other one can be stopped
# at any time, so latching it forever turns a passing collision into a server
# that has to be restarted by hand. The re-check only looks: it never spawns a
# daemon and never asks one to leave, so it cannot restart the tug-of-war it
# reports.
DAEMON_RECHECK_SECONDS = 10.0
# How often the client tries to restore a link nobody is asking for. A minute is
# the same cadence the extension heartbeat uses, so both ends recover on their
# own on the same clock. Set to 0 to switch the supervisor off.
SUPERVISE_SECONDS = 60.0

# Long enough for a capture of a window nothing is looking at, which measured
# between 70 ms and half a minute depending on whether Chrome was painting it,
# and short enough that a capture which will never arrive still ends in an
# answer rather than in whatever timeout the caller above us happens to have.
SCREENSHOT_TIMEOUT = 45.0

__all__ = [
    "CHROME_EXTENSION_ID",
    "TOKEN_MISMATCH_REASON",
    "ChromeBridge",
    "ChromeBridgeDriver",
    "ChromeBridgeElement",
    "ChromeBridgeError",
    "ChromeBridgeUnavailable",
    "get_chrome_bridge",
    "list_current_chrome_tabs",
    "spawn_bridge_daemon",
]


class _VersionConflict(RuntimeError):
    """The daemon on the port runs other code and would not step aside."""


@dataclass
class _PendingRequest:
    event: threading.Event
    connection: Any = None
    result: Any = None
    error: str | None = None
    # Set when the error was written by this side because the link ended, rather
    # than read off an answer the companion sent. See ChromeBridgeUnavailable.
    transport_failure: bool = False
    followed: Any = None  # {"from", "to"} when the companion redirected to a replacing tab


def _daemon_interpreter(environment: dict[str, str]) -> str:
    """Choose an interpreter that cannot make a console window on Windows.

    A uv-created virtual environment uses the same console redirector for both
    ``python.exe`` and ``pythonw.exe``. Starting that redirector without a
    console is not enough: it launches the real base ``python.exe`` without the
    caller's creation flags, and Windows gives that child a new console. Bypass
    the redirector and run the base GUI interpreter directly. CPython's Windows
    venv launcher uses ``__PYVENV_LAUNCHER__`` for the same hand-off, so setting
    it here keeps the daemon in the current virtual environment.
    """
    executable = sys.executable
    if not _IS_WINDOWS:
        return executable

    base_name = getattr(sys, "_base_executable", "") or executable
    base_executable = Path(base_name)
    pythonw = base_executable.with_name("pythonw.exe")
    if pythonw.is_file():
        executable = str(pythonw)
    elif base_executable.is_file():
        # Embedded/minimal distributions may omit pythonw.exe. Running the real
        # console interpreter with CREATE_NO_WINDOW is still safe; importantly,
        # it does not go through a redirector that can lose that flag.
        executable = str(base_executable)

    if executable != sys.executable and sys.prefix != sys.base_prefix:
        environment["__PYVENV_LAUNCHER__"] = sys.executable
    return executable


# subprocess exposes this only on Windows, and the Windows branch below is
# deliberately exercised on other platforms by tests that force _IS_WINDOWS.
# Reading the constant through the module would make that branch raise
# AttributeError off Windows, which is a test-only failure standing in for a
# code path that is correct - so the value is named once, here.
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def spawn_bridge_daemon(port: int) -> None:
    """Start the bridge daemon detached, so it outlives the process that needs it.

    Detaching matters twice over: the daemon must survive this MCP server, and it
    must not inherit its stdio, which is the MCP transport itself.
    """
    if not sys.executable:
        LOGGER.warning("No interpreter to start the bridge daemon with")
        return
    environment = dict(os.environ, WEB_SEARCH_NEO_BRIDGE_PORT=str(port))
    command = [_daemon_interpreter(environment), "-m", DAEMON_MODULE, "--bridge"]
    try:
        # CREATE_NO_WINDOW is ignored when combined with DETACHED_PROCESS; the
        # three DEVNULL handles keep the daemon off the MCP stdio transport.
        popen_detached(
            command,
            windows=_IS_WINDOWS,
            windows_flags=CREATE_NO_WINDOW,
            cwd=str(PROJECT_DIR),
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except OSError as exc:
        LOGGER.warning("Could not start the bridge daemon: %s: %s", type(exc).__name__, exc)


def _autospawn_enabled() -> bool:
    return os.getenv("WEB_SEARCH_NEO_BRIDGE_AUTOSPAWN", "1").strip().lower() not in {
        "0",
        "false",
        "no",
    }


def _env_seconds(name: str, fallback: float) -> float:
    try:
        return max(0.0, float(os.getenv(name, "")))
    except ValueError:
        return fallback


def _package_version() -> str:
    """The server version, read late: main defines it after it imports us."""
    try:
        from web_search_neo import main

        return str(main.__version__)
    except Exception:
        return ""


def _daemon_entry_version() -> str:
    """The version of ``main.py`` as it is on disk, without importing it.

    This is deliberately not :func:`_package_version`. That one answers "what
    code is this process running", read from the module imported when the server
    started; this one answers "what code would a daemon started now run", read
    from the file :data:`DAEMON_ENTRY` points at. The two differ for as long as a
    long-lived MCP server keeps running after the checkout was updated under it,
    and that gap is the only thing that can explain a replacement daemon
    reporting a version this server never asked for.
    """
    try:
        source = DAEMON_ENTRY.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("__version__"):
            _, _, value = stripped.partition("=")
            return value.strip().strip("\"'")
        if stripped.startswith("def ") or stripped.startswith("class "):
            # Past the module header; a later assignment would not be the banner.
            break
    return ""


class ChromeBridge:
    """Client of the bridge daemon that owns the port the Chrome companion dials.

    ``start()`` connects to that daemon and starts one if nobody answers;
    everything above this class keeps calling ``request``, ``status``,
    ``wait_connected`` and ``connected`` exactly as before. What the class no
    longer does is listen: the daemon outlives this process, which is what keeps
    the companion's badge on between agent calls and lets two MCP servers share
    one browser.
    """

    def __init__(
        self,
        host: str = DEFAULT_HOST,
        port: int | None = None,
        token: str | None = None,
        *,
        version: str | None = None,
        spawn: bool | Callable[[int], None] | None = None,
        connect_timeout: float | None = None,
        start_timeout: float | None = None,
    ) -> None:
        self.host = host
        self.port = int(port or bridge_daemon.bridge_port())
        # An explicit token belongs to the caller (tests); only the default
        # instance owns the on-disk secret and the extension's copy of it.
        self._token: str | None = token
        self._owns_token = token is None
        self._version = version
        self._spawn = self._resolve_spawn(spawn)
        self._connect_timeout = float(
            connect_timeout if connect_timeout is not None else _env_seconds(
                "WEB_SEARCH_NEO_BRIDGE_CONNECT_TIMEOUT", 12.0
            )
        )
        self._start_timeout = float(
            start_timeout if start_timeout is not None else _env_seconds(
                "WEB_SEARCH_NEO_BRIDGE_START_TIMEOUT", 2.0
            )
        )
        self._state_lock = threading.RLock()
        self._send_lock = threading.Lock()
        self.patience = Patience()  # how long to wait for a busy Chrome (bridge_patience.py)
        self._pending: dict[str, _PendingRequest] = {}
        # Old tab id -> the id Chrome replaced it with, as the companion reported.
        self._followed: dict[int, int] = {}
        self._daemon: Any = None
        self._daemon_version = ""
        self._daemon_pid: int | None = None
        # The other tenants of this bridge, as the daemon last described them.
        # Kept because nothing else in this process can know them: a second MCP
        # server is invisible from here, and the first sign of one used to be a
        # tab claim coming back refused.
        self._daemon_clients: int | None = None
        self._daemon_claims: list[dict[str, Any]] = []
        # tab id -> the browser run it was granted under. Kept so that a link
        # rebuilt after a drop can ask for the same tabs again: the daemon ties a
        # claim to the connection that made it, and connections do not last.
        self._claimed: dict[int, str | None] = {}
        self._browser_info: dict[str, Any] = {}
        self._connected = threading.Event()
        self._attempted = threading.Event()
        self._wake = threading.Event()
        self._closing = False
        self._thread: threading.Thread | None = None
        self._startup_error: str | None = None
        self._fatal_error: str | None = None
        # When the latched conflict above may be looked at again, and the flag
        # that keeps that second look passive.
        self._recheck_at = 0.0
        self._probe_only = False
        # The link used to be rebuilt only by whoever asked for the browser next:
        # after a drop - a restarted Chrome, a daemon that went away - the client
        # sat idle until a tool call happened to arrive, and the first call after
        # the outage was the one that paid for reconnecting. A supervisor makes
        # the recovery happen on its own, so by the time a call arrives the link
        # is usually already back.
        self._supervisor: threading.Thread | None = None
        self._supervise_every = _env_seconds(
            "WEB_SEARCH_NEO_BRIDGE_SUPERVISE_SECONDS", SUPERVISE_SECONDS
        )

    @staticmethod
    def _resolve_spawn(
        spawn: bool | Callable[[int], None] | None,
    ) -> Callable[[int], None] | None:
        if callable(spawn):
            return spawn
        if spawn is False:
            return None
        if spawn is None and not _autospawn_enabled():
            return None
        return spawn_bridge_daemon

    def _expected_version(self) -> str:
        if self._version is None:
            self._version = _package_version()
        return self._version

    def _ensure_token(self) -> str:
        """Return the shared secret, publishing it to the extension when we own it."""
        with self._state_lock:
            if self._token is None:
                self._token = bridge_auth.load_or_create_token()
            token = self._token
            owns = self._owns_token
        if owns:
            try:
                bridge_auth.write_extension_token(token)
            except OSError as exc:
                # A read-only checkout still works if the companion copy is current.
                LOGGER.warning(
                    "Could not refresh the companion token file: %s: %s",
                    type(exc).__name__,
                    exc,
                )
        return token

    # -- link to the daemon ------------------------------------------------

    def start(self) -> None:
        """Make sure a daemon is reachable, without blocking longer than it takes."""
        with self._state_lock:
            if self._fatal_error:
                if time.monotonic() < self._recheck_at:
                    return
                # The conflict describes another process, and that one can be
                # stopped or updated at any moment. Look again - but only look:
                # a probe neither starts a daemon nor asks one to leave, so it
                # cannot restart the fight the latch exists to end.
                self._recheck_at = time.monotonic() + _env_seconds(
                    "WEB_SEARCH_NEO_BRIDGE_RECHECK_SECONDS", DAEMON_RECHECK_SECONDS
                )
                self._probe_only = True
                self._fatal_error = None
            if self._thread is None or not self._thread.is_alive():
                self._closing = False
                self._wake.clear()
                self._attempted.clear()
                self._thread = threading.Thread(
                    target=self._maintain_link,
                    name="web-search-neo-bridge-client",
                    daemon=True,
                )
                self._thread.start()
            self._ensure_supervisor()
        # The link keeps forming in the background: a caller that needs the
        # browser waits on wait_connected, not on this.
        self._attempted.wait(timeout=max(0.0, self._start_timeout))

    def _supervise(self) -> None:
        """Keep trying to restore the link while nobody is asking for it.

        Deliberately thin: it calls the same ``start`` an ordinary caller would,
        so the version-conflict latch and the probe-only rule keep working and a
        conflict is still not retried in a tight loop.
        """
        while not self._closing:
            if self._wake.wait(self._supervise_every):
                return
            if self._closing or self._connected.is_set():
                continue
            try:
                self.start()
            except Exception as exc:            # noqa: BLE001 - a supervisor never dies
                LOGGER.debug("Supervisor could not restore the bridge link: %s", exc)

    def _ensure_supervisor(self) -> None:
        if self._supervise_every <= 0:
            return
        if self._supervisor is not None and self._supervisor.is_alive():
            return
        self._supervisor = threading.Thread(
            target=self._supervise,
            name="web-search-neo-bridge-supervisor",
            daemon=True,
        )
        self._supervisor.start()

    def _maintain_link(self) -> None:
        delay = 0.0
        while not self._closing:
            if delay and self._wake.wait(delay):
                break
            try:
                connection = self._establish()
            except _VersionConflict as exc:
                # Latched on purpose: retrying in a tight loop would restart the
                # very tug-of-war over the port that this reports. The latch runs
                # out after DAEMON_RECHECK_SECONDS, and the look that follows is
                # passive, so the state clears itself once the other side is gone
                # instead of outliving it until someone restarts this server.
                with self._state_lock:
                    self._fatal_error = str(exc)
                    self._startup_error = str(exc)
                    self._recheck_at = time.monotonic() + _env_seconds(
                        "WEB_SEARCH_NEO_BRIDGE_RECHECK_SECONDS", DAEMON_RECHECK_SECONDS
                    )
                    self._probe_only = False
                LOGGER.error("%s", exc)
                self._attempted.set()
                return
            except Exception as exc:
                self._startup_error = f"{type(exc).__name__}: {exc}"
                LOGGER.warning("No bridge daemon on %s:%s: %s", self.host, self.port, exc)
                self._attempted.set()
                delay = min(max(delay * 2, 0.5), 5.0)
                continue
            self._startup_error = None
            delay = 0.5
            self._attempted.set()
            self._read_until_closed(connection)
        self._attempted.set()

    def _protocol_conflict(self, theirs: Any) -> str:
        """The refusal, naming what actually differs.

        Versions differing is not a reason two processes cannot work together -
        that was the mistake the old message made, and it sent people hunting for
        a second checkout that was not there. The frames differing is a reason,
        and it is the only one, so the numbers that differ are in the sentence.
        """
        return (
            f"The bridge daemon on {self.host}:{self.port} speaks bridge protocol {theirs} "
            f"and this server speaks {PROTOCOL}, so this server cannot use it. The two are "
            "different revisions of Web Search Neo: bring them to the same one, or stop "
            "that daemon's process so this server can start one it understands."
        )

    def _verdict(self, acknowledgement: dict[str, Any], expected: str) -> tuple[str, str]:
        """Decide what to do with the daemon that just introduced itself.

        Three answers, and only one of them refuses to work:

        ``link``
            Its code can serve ours. That includes a daemon *newer* than this
            server: a long-lived MCP client keeps running the revision it was
            started with, so after a ``git pull`` the daemon on the port is
            routinely ahead of the server talking to it, and treating that as a
            fault took the browser away from a machine where everything was up to
            date. Same protocol means the frames mean the same thing, which is
            what sharing a companion actually requires. A daemon that reports no
            version, or one whose version cannot be ranked against ours, is
            linked to as well rather than evicted on a guess.
        ``replace``
            Strictly older, so it predates this server and would serve code we
            have already moved past. This is the case the replacement exists for.
        ``incompatible``
            The frames themselves differ - a bridge protocol this server does not
            speak - and the daemon is not ours to replace. Naming the protocol is
            the point: "version 1.3.9 vs 1.3.8" says nothing about whether the
            two can work together, and it was the reason the old message had to
            guess at a cause.
        """
        daemon_version = str(acknowledgement.get("version") or "")
        raw_protocol = acknowledgement.get("protocol")
        protocol = raw_protocol if isinstance(raw_protocol, int) else None
        order = bridge_daemon.compare_versions(daemon_version, expected)
        if protocol is not None and protocol != PROTOCOL:
            # A daemon that accepted our hello and then acknowledged with another
            # protocol number is not something either side should paper over.
            return "incompatible", self._protocol_conflict(protocol)
        if not expected or not daemon_version or order is None or order >= 0:
            return "link", ""
        return "replace", ""

    def _outdated_daemon(
        self, daemon_version: str, expected: str, *, replaced: bool
    ) -> str:
        """Say why the daemon on the port is older than this server, and stays so.

        The old wording named the only cause anyone had thought of - a second
        checkout on the same port - and stated it as fact. There is a commoner
        one: this server is running the revision it was started with, so a
        checkout that changed underneath it hands every daemon it spawns a
        version the server does not recognise. That is visible from here, so it
        is said rather than guessed at.
        """
        disk = _daemon_entry_version()
        cause = (
            "Another checkout of Web Search Neo is running against the same port; "
            "stop it, then restart this server."
        )
        if disk and disk != expected:
            cause = (
                f"{DAEMON_ENTRY} is version {disk}, so this server is running code that is "
                "no longer on disk - restart this MCP server to pick the checkout up. If "
                "the versions still disagree afterwards, another checkout of Web Search "
                "Neo is holding the same port."
            )
        # A re-check of a latched conflict starts nothing, and claiming a
        # replacement that never happened would send the reader looking for it.
        attempt = (
            f", and the daemons started in its place reported {daemon_version} as well"
            if replaced
            else " still"
        )
        return (
            f"The bridge daemon on {self.host}:{self.port} reports version "
            f"{daemon_version}{attempt}, older than this server's {expected}. {cause}"
        )

    def _establish(self) -> Any:
        """Connect to the daemon, starting or replacing one when that is needed."""
        # The generous budget is there to cover a daemon we start ourselves; with
        # nobody allowed to start one, waiting that long only delays the answer.
        with self._state_lock:
            # Consumed here, not left standing: the passive look is one attempt.
            # A flag that outlived it would silently disable autospawn for the
            # rest of the process the first time a probe found nothing listening.
            probe_only = self._probe_only
            self._probe_only = False
        may_spawn = self._spawn is not None and not probe_only
        budget = self._connect_timeout if may_spawn else min(self._connect_timeout, 1.0)
        deadline = time.monotonic() + budget
        spawned = False
        replacements = 0
        retired: set[Any] = set()
        while True:
            if self._closing:
                raise ChromeBridgeError("The bridge client is shutting down")
            try:
                connection = self._dial()
            except OSError:
                # Nothing answers the port, so there is no daemon left to describe;
                # keeping the last one's version would make `status()` report a
                # process that is gone.
                self._forget_daemon()
                if not spawned and may_spawn:
                    LOGGER.info(
                        "Nothing is listening on %s:%s; starting the bridge daemon",
                        self.host,
                        self.port,
                    )
                    self._spawn(self.port)
                    spawned = True
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.15)
                continue
            acknowledgement = self._handshake(connection)
            # Whatever is decided below, this is the daemon that is on the port.
            # Recording it here is what keeps an error and `status()` from naming
            # two different daemons in the same answer.
            self._remember_daemon(acknowledgement)
            daemon_version = str(acknowledgement.get("version") or "")
            expected = self._expected_version()
            verdict, detail = self._verdict(acknowledgement, expected)
            if verdict == "link":
                if daemon_version and daemon_version != expected:
                    LOGGER.info(
                        "Bridge daemon %s serves this server (%s); versions differ but the "
                        "protocol does not",
                        daemon_version,
                        expected,
                    )
                try:
                    self._refresh_state(connection)
                except Exception:
                    with self._state_lock:
                        if self._daemon is connection:
                            self._daemon = None
                    close_quietly(connection, 1000, "The daemon handshake did not finish")
                    raise
                return connection
            if verdict == "incompatible":
                close_quietly(connection, 1000, "Incompatible bridge daemon")
                raise _VersionConflict(detail)
            pid = acknowledgement.get("pid")
            identity = acknowledgement.get("instance") or pid
            if identity in retired:
                # The daemon we told to leave has not finished dying yet.
                close_quietly(connection, 1000, "Waiting for the replaced daemon to exit")
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Bridge daemon {pid} did not exit after it was asked to"
                    )
                time.sleep(0.2)
                continue
            if probe_only:
                # Re-checking a latched conflict must not evict anything: the
                # point of looking again is to notice that it has cleared.
                close_quietly(connection, 1000, "Version mismatch")
                raise _VersionConflict(
                    self._outdated_daemon(daemon_version, expected, replaced=False)
                )
            replacements += 1
            if replacements > MAX_DAEMON_REPLACEMENTS:
                close_quietly(connection, 1000, "Version mismatch")
                raise _VersionConflict(
                    self._outdated_daemon(daemon_version, expected, replaced=True)
                )
            LOGGER.info(
                "Bridge daemon %s (pid %s) predates this server (%s); replacing it",
                daemon_version,
                pid,
                expected,
            )
            self._retire(connection, expected)
            retired.add(identity)
            # The port is about to be free, so the next refusal is ours to answer.
            spawned = False

    def _dial(self) -> Any:
        from websockets.sync.client import connect

        return connect(
            f"ws://{self.host}:{self.port}",
            open_timeout=5.0,
            ping_interval=20,
            ping_timeout=20,
            max_size=MAX_FRAME_BYTES,
        )

    def _handshake(self, connection: Any) -> dict[str, Any]:
        """Mutual challenge-response; the raw token never goes over the wire."""
        fields = {
            "role": "client",
            "version": self._expected_version(),
            "client": {
                "pid": os.getpid(),
                "program": Path(sys.argv[0] or "python").name,
                "instance": self.__dict__.setdefault("_client_instance", uuid.uuid4().hex),
                "name": os.getenv("WEB_SEARCH_NEO_AGENT_NAME", "")[:64] or None,  # badge name
            },
        }
        try:
            return bridge_handshake.client_handshake(
                connection, token=self._ensure_token(), protocol=PROTOCOL, fields=fields
            )
        except bridge_handshake.HandshakeFailure as exc:
            if exc.refused_protocol is not None:
                # A daemon of another revision: the one skew that is a real
                # incompatibility, so it stops instead of retrying.
                raise _VersionConflict(self._protocol_conflict(exc.refused_protocol)) from exc
            raise ChromeBridgeError(str(exc)) from exc

    def _remember_daemon(self, acknowledgement: dict[str, Any]) -> None:
        with self._state_lock:
            self._daemon_version = str(acknowledgement.get("version") or "")
            self._daemon_pid = acknowledgement.get("pid")

    def _forget_daemon(self) -> None:
        """Stop describing a daemon this client is no longer talking to.

        ``version`` and ``pid`` used to survive every drop, so a server that had
        once linked to a matching daemon kept reporting that daemon's numbers
        while the port was held by a different process - the answer said
        ``linked: false`` and named the version of the one that was gone, next to
        a ``startup_error`` naming the one that is there. Two versions in one
        answer is not a detail: the version is exactly what the reader is trying
        to establish.
        """
        with self._state_lock:
            self._daemon_version = ""
            self._daemon_pid = None

    def _retire(self, connection: Any, expected: str) -> None:
        request_id = uuid.uuid4().hex
        try:
            connection.send(
                json.dumps(
                    {
                        "type": "control",
                        "id": request_id,
                        "method": "shutdown",
                        "reason": f"replaced by version {expected}",
                    }
                )
            )
            # The daemon acks before it stops, and waiting for that ack is what
            # keeps the next dial from landing on a daemon that is already
            # refusing connections - a 503 that surfaces as an unexplained
            # transport error instead of the version conflict being handled here.
            # It has to be *that* ack, though: the daemon pushes state to every
            # client whenever the crowd or the claims change, so the next frame
            # on the wire is not reliably the answer to this question.
            deadline = time.monotonic() + 5.0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("the outdated daemon did not acknowledge the stop")
                frame = json.loads(connection.recv(timeout=remaining))
                if isinstance(frame, dict) and str(frame.get("id", "")) == request_id:
                    break
        except Exception as exc:
            LOGGER.warning(
                "The outdated bridge daemon did not answer the stop request: %s: %s",
                type(exc).__name__,
                exc,
            )
        close_quietly(connection, 1000, "Replaced by a newer server")

    def _control_inline(
        self,
        connection: Any,
        method: str,
        fields: dict[str, Any] | None = None,
        timeout: float = 5.0,
    ) -> Any:
        """Ask one control question on a link whose reader thread has not started.

        Between the handshake and ``_read_until_closed`` nobody is draining the
        socket, so a question asked here has to read its own answer - and hand
        every other frame to the ordinary dispatcher on the way, because the
        daemon pushes state whenever it likes and those frames arrive first.
        """
        request_id = uuid.uuid4().hex
        pending = _PendingRequest(event=threading.Event(), connection=connection)
        with self._state_lock:
            self._pending[request_id] = pending
        try:
            connection.send(
                json.dumps(
                    {"type": "control", "id": request_id, "method": method, **(fields or {})}
                )
            )
            deadline = time.monotonic() + timeout
            while not pending.event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"The bridge daemon did not answer '{method}'")
                frame = json.loads(connection.recv(timeout=remaining))
                if isinstance(frame, dict):
                    self._dispatch(frame)
        finally:
            with self._state_lock:
                self._pending.pop(request_id, None)
        if pending.error:
            raise ChromeBridgeError(str(pending.error))
        return pending.result

    def _refresh_state(self, connection: Any) -> None:
        """Ask the fresh link what the browser is doing before anyone calls status."""
        with self._state_lock:
            self._daemon = connection
        self._apply_state(self._control_inline(connection, "status") or {})
        self._reassert_claims(connection)

    def _reassert_claims(self, connection: Any) -> None:
        """Ask again for the tabs we already hold, on a link that is new.

        A claim belongs to a connection: a daemon we have just reconnected to -
        or one that restarted under us - knows nothing about ours. Saying nothing
        would let the guard evaporate silently at the moment it is most likely to
        matter, since a daemon restart is exactly when another agent is starting
        up too. Anything a newcomer took while we were away is dropped from our
        own book and said out loud, so that a caller reading
        :attr:`claimed_tabs` is never told it owns a tab that it does not.
        """
        with self._state_lock:
            remembered = list(self._claimed.items())
        for tab_id, granted_run in remembered:
            # The run travels with the claim. A daemon that has just started has
            # not met the companion yet, and without this it records the claim as
            # belonging to no browser in particular - then voids it seconds later,
            # when the companion says hello and the daemon reads its own former
            # ignorance as a browser change.
            fields: dict[str, Any] = {"tab_id": tab_id}
            if isinstance(granted_run, str) and granted_run:
                fields[bridge_daemon.BROWSER_RUN_KEY] = granted_run
            try:
                answer = self._control_inline(connection, "claim_tab", fields)
            except Exception as exc:
                # A daemon that cannot answer at all is either too old to know
                # about claims or already gone; the next link will try again, and
                # forgetting our claims here would only make the next agent's
                # question easier to answer wrongly.
                LOGGER.warning(
                    "Could not re-claim tab %s on the new bridge link: %s: %s",
                    tab_id,
                    type(exc).__name__,
                    exc,
                )
                return
            if isinstance(answer, dict) and answer.get("granted"):
                with self._state_lock:
                    if tab_id in self._claimed:
                        self._claimed[tab_id] = answer.get("browser_run") or granted_run
                continue
            with self._state_lock:
                self._claimed.pop(tab_id, None)
            LOGGER.warning(
                "Tab %s was taken over while this server was not linked to the bridge: %s",
                tab_id,
                (answer or {}).get("reason") if isinstance(answer, dict) else answer,
            )

    def _read_until_closed(self, connection: Any) -> None:
        try:
            for raw_message in connection:
                try:
                    frame = json.loads(raw_message)
                except (TypeError, ValueError):
                    LOGGER.warning("The bridge daemon sent a frame that is not JSON")
                    continue
                if isinstance(frame, dict):
                    self._dispatch(frame)
        except Exception as exc:
            LOGGER.info("Bridge daemon link ended: %s: %s", type(exc).__name__, exc)
        finally:
            with self._state_lock:
                if self._daemon is connection:
                    self._daemon = None
                    self._browser_info = {}
                    self._connected.clear()
                    self._daemon_version = ""
                    self._daemon_pid = None
                    # Who else was on the bridge is a fact about a daemon we no
                    # longer talk to; reporting it after the link ended would
                    # describe a room this process has left.
                    self._daemon_clients = None
                    self._daemon_claims = []
            # A caller blocked on an answer that can no longer come must be told
            # so, rather than sit out its whole timeout.
            self._fail_pending(
                "The bridge daemon stopped while the command was in flight", connection
            )

    def _dispatch(self, frame: dict[str, Any]) -> None:
        kind = frame.get("type")
        if kind in {"result", "control_result"}:
            request_id = str(frame.get("id", ""))
            with self._state_lock:
                pending = self._pending.get(request_id)
            if pending is None:
                LOGGER.warning("Dropped a late bridge result for id %s", request_id)
                return
            pending.result = frame.get("result")
            pending.error = frame.get("error")
            pending.followed = frame.get("tab_followed")
            pending.event.set()
        elif kind == "extension":
            self._apply_state(frame)
        elif kind == "pong":
            return
        else:
            LOGGER.warning("Ignored unknown bridge daemon frame type %r", kind)

    def _apply_state(self, state: dict[str, Any]) -> None:
        lost: list[int] = []
        with self._state_lock:
            self._browser_info = dict(state.get("browser") or {})
            if state.get("version") is not None:
                self._daemon_version = str(state.get("version") or "")
            if state.get("pid") is not None:
                self._daemon_pid = state.get("pid")
            if isinstance(state.get("clients"), int):
                self._daemon_clients = int(state["clients"])
            if isinstance(state.get("claims"), list):
                self._daemon_claims = [
                    dict(item) for item in state["claims"] if isinstance(item, dict)
                ]
            if state.get("connected"):
                self._connected.set()
            else:
                self._connected.clear()
            # Every companion connect pushes this state, so it is also where we
            # learn that the browser changed under us. The daemon has already
            # dropped the claims of the browser that is gone; keeping them in our
            # own book would leave `claimed_tabs` promising tabs that now belong
            # to whoever asks next. A claim granted before anyone knew the run is
            # adopted into it, exactly as the daemon adopts its copy.
            run = self._browser_info.get(bridge_daemon.BROWSER_RUN_KEY)
            if isinstance(run, str) and run:
                for tab_id, granted_run in list(self._claimed.items()):
                    if granted_run is None:
                        self._claimed[tab_id] = run
                    elif granted_run != run:
                        self._claimed.pop(tab_id, None)
                        lost.append(tab_id)
        for tab_id in lost:
            LOGGER.warning(
                "Tab %s belonged to a browser that is no longer the one on the bridge; "
                "this server no longer holds it",
                tab_id,
            )

    def _fail_pending(self, message: str, connection: Any | None = None) -> None:
        with self._state_lock:
            pending_items = [
                item
                for item in self._pending.values()
                if connection is None or item.connection is connection
            ]
        for pending in pending_items:
            if not pending.error:
                pending.error = message
                # Nobody answered this; the link under it ended. Marked so the
                # waiter raises ChromeBridgeUnavailable rather than passing a
                # dead link off as the companion's verdict.
                pending.transport_failure = True
            pending.event.set()

    # -- public surface ----------------------------------------------------

    def wait_connected(self, timeout: float = 0.0) -> bool:
        self.start()
        if self._fatal_error:
            return False
        return self._connected.wait(max(0.0, timeout))

    @property
    def connected(self) -> bool:
        return self.wait_connected(0.0)

    @property
    def startup_error(self) -> str | None:
        self.start()
        return self._startup_error

    @property
    def browser_info(self) -> dict[str, Any]:
        """What the connected companion says about its browser.

        The daemon keeps this dictionary and hands it to us twice over: in the
        ``status`` control answer this client asks for the moment a link is
        established - which is what makes it correct when we attach to a daemon
        that has been linked to a companion for hours - and in the ``extension``
        state pushed to every client whenever the companion connects or drops.
        Both paths land in ``_apply_state``, so there is one shape to read:

            {"name": "Chrome",              # what the companion calls itself
             "extension_version": "1.3.2",  # its manifest version
             "code_hash": "ab12...",         # sha256 of the worker it runs, or None
             "browser_run": "9f3c...b1"}    # str | None, see below

        ``browser_run`` is a 32-character hex string minted by the companion once
        per browser run: identical across service worker restarts within one run,
        different after Chrome is closed and reopened. It is the only thing that
        can tell a caller that a tab id it stored earlier now belongs to a
        different browser, because ids restart with the browser and the daemon
        does not. Compare the value recorded when a session was created with the
        value here; if they differ, the tab id in that session names some other
        tab, quite possibly one of the user's.

        Two values need care:

        * ``None`` means the companion is older than 1.3.2 and mints no identity.
          Nothing can be concluded from it, in either direction.
        * The whole dictionary is empty (so ``.get("browser_run")`` is ``None``)
          while no companion is connected. Check ``connected`` first; a session
          cannot be checked against a browser that is not there.
        """
        with self._state_lock:
            return dict(self._browser_info)

    @property
    def browser_run(self) -> str | None:
        """Shorthand for ``browser_info.get("browser_run")``; see there."""
        with self._state_lock:
            return self._browser_info.get(bridge_daemon.BROWSER_RUN_KEY)

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> Any:
        """Ask the companion something and return its answer.

        Raises :class:`ChromeBridgeUnavailable` when the question never reached
        the companion and plain :class:`ChromeBridgeError` when it did and came
        back refused; ``TimeoutError`` when it was sent and nothing came back.
        """
        if not self.wait_connected(min(max(timeout, 0.0), 3.0)):
            message = unavailable(self.port, chrome_running())["message"]
            detail = f" Bridge on port {self.port}: {self._startup_error}" if self._startup_error else ""
            raise ChromeBridgeUnavailable(message + detail)
        request_id, started = uuid.uuid4().hex, self.patience.clock()
        with self._state_lock:
            connection = self._daemon
            pending = _PendingRequest(event=threading.Event(), connection=connection)
            self._pending[request_id] = pending
        if connection is None:
            with self._state_lock:
                self._pending.pop(request_id, None)
            raise ChromeBridgeUnavailable(unavailable(self.port, chrome_running())["message"])
        try:
            payload = json.dumps(
                {"type": "command", "id": request_id, "method": method, "params": params or {}},
                ensure_ascii=False,
            )
            try:
                with self._send_lock:
                    connection.send(payload)
            except Exception as exc:
                # The link can drop between the check above and this send, and a
                # raw websocket error here would reach the agent as a stack trace.
                raise ChromeBridgeUnavailable(
                    f"The bridge daemon link dropped while sending '{method}': {exc}"
                ) from exc
            if isinstance(timeout, AttachWait):
                tab_id = int((params or {})["tabId"])
                timeout.wait(pending.event, tab_id, lambda limit: self.request("tabs.get", {"tabId": tab_id}, limit))
                self.patience.note("debugger.attach", self.patience.clock() - started)
            else:
                self.patience.wait(pending.event, method, timeout, started)
            if pending.error:
                if pending.transport_failure:
                    raise ChromeBridgeUnavailable(pending.error)
                raise ChromeBridgeError(pending.error)
            if isinstance(pending.followed, dict):
                self._note_followed(pending.followed)
            if method == "tabs.create" and isinstance(pending.result, dict) and bridge_daemon.BROWSER_RUN_KEY in pending.result:
                with self._state_lock:
                    self._claimed[int(pending.result["id"])] = pending.result[bridge_daemon.BROWSER_RUN_KEY]
            return pending.result
        finally:
            with self._state_lock:
                self._pending.pop(request_id, None)

    def _note_followed(self, followed: dict[str, Any]) -> None:
        try:
            with self._state_lock:
                self._followed[int(followed["from"])] = int(followed["to"])
        except (KeyError, TypeError, ValueError):
            pass

    def take_followed(self, tab_id: int | None) -> int | None:
        """The replacing tab the companion redirected ``tab_id`` to, once; else None."""
        if tab_id is None:
            return None
        with self._state_lock:
            return self._followed.pop(int(tab_id), None)

    def status(self, wait_seconds: float = 0.0) -> dict[str, Any]:
        """The bridge as a caller sees it; ``browser`` is :attr:`browser_info`.

        ``daemon.version`` is what the daemon on the port said in the handshake
        this client last completed, whether or not it went on to link to it, and
        ``daemon.server_version`` is this server's own. Both are there because a
        skew between them is the thing being diagnosed, and one number cannot
        show a difference.

        ``daemon.clients`` counts every MCP server on this bridge, this one
        included, and ``daemon.claims`` lists every tab any of them is driving,
        with ``mine`` telling ours from theirs. Neither can be worked out inside
        this process, and without them "is another agent using this browser?" had
        no answer short of trying something and being refused.

        ``held_seconds`` on a claim is worked out here, from the wall-clock
        instant the daemon sent, rather than taken ready-made: the claim list
        arrives when a claim changes and is then read whenever somebody asks, so
        a duration measured at send time would age silently in between and report
        a tab held for an hour as one held for a second.
        """
        connected = self.wait_connected(wait_seconds)
        server_version = self._expected_version()
        now = time.time()
        with self._state_lock:
            mine = set(self._claimed)
            daemon = {
                "linked": self._daemon is not None,
                "version": self._daemon_version or None,
                "pid": self._daemon_pid,
                "server_version": server_version or None,
                "clients": self._daemon_clients,
                "claims": [
                    {
                        **claim,
                        "mine": claim.get("tab_id") in mine,
                        "held_seconds": round(
                            max(0.0, now - float(claim.get("since") or now)), 1
                        ),
                    }
                    for claim in self._daemon_claims
                ],
            }
        return {
            "connected": connected,
            "host": self.host,
            "port": self.port,
            "startup_error": self._startup_error,
            "browser": self.browser_info,
            "daemon": daemon,
        }

    def _control(
        self, method: str, fields: dict[str, Any] | None = None, timeout: float = 5.0
    ) -> Any:
        """Ask the daemon something about itself, rather than asking the browser."""
        self.start()
        with self._state_lock:
            connection = self._daemon
            if connection is None:
                raise ChromeBridgeError(
                    f"No bridge daemon is linked, so '{method}' could not be asked"
                )
            request_id = uuid.uuid4().hex
            pending = _PendingRequest(event=threading.Event(), connection=connection)
            self._pending[request_id] = pending
        try:
            payload = json.dumps(
                {"type": "control", "id": request_id, "method": method, **(fields or {})}
            )
            try:
                with self._send_lock:
                    connection.send(payload)
            except Exception as exc:
                raise ChromeBridgeError(
                    f"The bridge daemon link dropped while asking '{method}': {exc}"
                ) from exc
            if not pending.event.wait(max(0.1, timeout)):
                raise TimeoutError(f"The bridge daemon did not answer '{method}'")
            if pending.error:
                raise ChromeBridgeError(str(pending.error))
            return pending.result
        finally:
            with self._state_lock:
                self._pending.pop(request_id, None)

    def claim_tab(self, tab_id: int, timeout: float = 5.0) -> dict[str, Any]:
        """Ask the daemon for exclusive use of one Chrome tab.

        Several MCP servers can now drive one browser, and the guard that keeps
        two of them off one tab cannot live in either process. The daemon holds
        it, and this is how to ask. The answer is always a dictionary with a
        ``status`` of exactly one of three words, because the three mean
        different things and only one of them is a "no":

        ``granted``
            The tab is yours until the first of three things happens: you release
            it, this client's link to the daemon ends, or the browser behind the
            bridge turns out to be a different one. ``browser_run`` is the run the
            claim is tied to - record it with the session, because a claim is
            about a tab id, and tab ids only mean anything within one browser run.
            A link this client rebuilds by itself does not end the claim: the
            remembered run travels with the re-assert, so the daemon puts it back
            where it belongs.
        ``refused``
            Somebody else is driving that tab. ``reason`` is a sentence written
            to be shown to a person, and ``holder`` describes the other client.
            Do not start the session.
        ``unavailable``
            The daemon could not confirm ownership. ``granted`` is false and
            ``reason`` describes the failure.

        Only ``profile_mode: "current"`` has a browser to share; the Selenium
        modes drive a Chrome of their own, where a claim is meaningless and this
        call is simply not needed.
        """
        try:
            answer = self._control("claim_tab", {"tab_id": int(tab_id)}, timeout=timeout)
        except Exception as exc:
            # A refusal is a well-formed answer. Anything else - no daemon, an
            # unknown-method error from a daemon that predates claims, a dropped
            # link - means the question was never put, which is a different fact.
            return {
                "status": "unavailable",
                "granted": False,
                "tab_id": int(tab_id),
                "reason": f"The bridge daemon could not be asked about tab {tab_id}: {exc}",
            }
        if not isinstance(answer, dict):
            return {
                "status": "unavailable",
                "granted": False,
                "tab_id": int(tab_id),
                "reason": f"The bridge daemon answered a tab claim with {answer!r}",
            }
        granted = bool(answer.get("granted"))
        with self._state_lock:
            if granted:
                self._claimed[int(tab_id)] = answer.get("browser_run")
            else:
                self._claimed.pop(int(tab_id), None)
        return {
            "status": "granted" if granted else "refused",
            "granted": granted,
            "tab_id": int(tab_id),
            "browser_run": answer.get("browser_run"),
            "reason": answer.get("reason"),
            "holder": answer.get("holder"),
        }

    @property
    def claimed_tabs(self) -> tuple[int, ...]:
        """The tabs this client holds, as far as it knows.

        A tab leaves this list when it is released, and also when a reconnect
        finds that somebody else took it in the meantime, so it is safe to read
        as "may I still drive this?" - as long as the answer is understood to be
        this process's view of a fact the daemon owns.
        """
        with self._state_lock:
            return tuple(sorted(self._claimed))

    def release_tab(self, tab_id: int, timeout: float = 5.0) -> dict[str, Any]:
        """Give a claimed tab back. Never raises: letting go must always work.

        Returns ``{"released": bool, "tab_id": int, "reason": str | None}``.
        ``released`` is ``False`` when the daemon could not be reached or the tab
        was not ours, neither of which a caller can do anything about - and both
        of which are handled anyway, because a client's claims are dropped when
        its link to the daemon ends.
        """
        with self._state_lock:
            self._claimed.pop(int(tab_id), None)
        try:
            answer = self._control("release_tab", {"tab_id": int(tab_id)}, timeout=timeout)
        except Exception as exc:
            return {"released": False, "tab_id": int(tab_id), "reason": str(exc)}
        if not isinstance(answer, dict):
            return {"released": False, "tab_id": int(tab_id), "reason": "unreadable answer"}
        return {
            "released": bool(answer.get("released")),
            "tab_id": int(tab_id),
            "reason": answer.get("reason"),
        }

    def stop_daemon(self, reason: str = "requested") -> bool:
        """Ask the daemon to exit; ``stop_problem`` says why a False came back.

        While something accepts on the port, wait up to 15 s for the link: a cold
        process can outlast the start timeout mid-handshake. ``stop_problem`` is
        None for a free port, else names a listener that never completed it.
        """
        self.stop_problem: str | None = None
        self.start()
        try:  # nothing accepting on the port: there is no daemon to wait for
            socket.create_connection((self.host, self.port), timeout=1.0).close()
        except OSError:
            return False
        deadline = time.monotonic() + 15.0
        while (connection := self._daemon) is None and time.monotonic() < deadline:
            time.sleep(0.05)
        if connection is None:
            self.stop_problem = (f"something is listening on {self.host}:{self.port} but did not "
                                 f"complete the bridge handshake ({self._startup_error or 'no answer'})")
            return False
        self._closing = True
        self._wake.set()
        request_id = uuid.uuid4().hex
        pending = _PendingRequest(event=threading.Event(), connection=connection)
        with self._state_lock:
            self._pending[request_id] = pending
        try:
            with self._send_lock:
                connection.send(
                    json.dumps(
                        {
                            "type": "control",
                            "id": request_id,
                            "method": "shutdown",
                            "reason": reason,
                        }
                    )
                )
            return pending.event.wait(5.0) and not pending.error
        except Exception as exc:
            LOGGER.warning(
                "Could not ask the bridge daemon to stop: %s: %s", type(exc).__name__, exc
            )
            return False
        finally:
            with self._state_lock:
                self._pending.pop(request_id, None)

    def shutdown(self) -> None:
        """Let go of the daemon. The daemon itself stays up, which is the point."""
        self._closing = True
        self._wake.set()
        with self._state_lock:
            connection = self._daemon
            thread = self._thread
        if connection is not None:
            close_quietly(connection, 1000, "The MCP server is going away")
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)


_bridge = ChromeBridge()


def get_chrome_bridge() -> ChromeBridge:
    return _bridge


class _BridgeService:
    def stop(self) -> None:
        return None


class ChromeBridgeElement:
    """Small Selenium WebElement subset backed by a stable CSS selector or, for a ref
    handle or piercing path, the JS ``expression`` that finds it (cdp/element_handles)."""

    def __init__(
        self, driver: "ChromeBridgeDriver", selector: str, index: int = 0, expression: str | None = None
    ) -> None:
        self.parent = driver
        self.selector = selector
        self.index = max(0, int(index))
        self.expression = expression

    @property
    def tag_name(self) -> str:
        return str(
            self.parent.execute_script(
                "return arguments[0].tagName.toLowerCase();", self
            )
        )

    def get_attribute(self, name: str) -> Any:
        return self.parent.execute_script(
            "const el=arguments[0], name=arguments[1];"
            "if (name === 'value') return el.value;"
            "if (name === 'checked') return el.checked;"
            "return el.getAttribute(name);",
            self,
            name,
        )

    def is_selected(self) -> bool:
        return bool(self.parent.execute_script("return !!arguments[0].checked;", self))

    def is_displayed(self) -> bool:
        return bool(
            self.parent.execute_script(
                "const el=arguments[0], r=el.getBoundingClientRect(), s=getComputedStyle(el);"
                "return !!(r.width && r.height && s.display !== 'none' && "
                "s.visibility !== 'hidden' && s.opacity !== '0');",
                self,
            )
        )

    def is_enabled(self) -> bool:
        return not bool(
            self.parent.execute_script(
                "return !!(arguments[0].disabled || arguments[0].getAttribute('aria-disabled') === 'true');",
                self,
            )
        )

    def click(self) -> None:
        point = self.parent.execute_script(
            "arguments[0].scrollIntoView({block:'center',inline:'center'});"
            "const r=arguments[0].getBoundingClientRect();"
            "return {x:r.left+r.width/2,y:r.top+r.height/2};",
            self,
        )
        for event_type, buttons in (("mouseMoved", 0), ("mousePressed", 1), ("mouseReleased", 0)):
            self.parent.execute_cdp_cmd(
                "Input.dispatchMouseEvent",
                {
                    "type": event_type,
                    "x": point["x"],
                    "y": point["y"],
                    "button": "left" if event_type != "mouseMoved" else "none",
                    "buttons": buttons,
                    "clickCount": 1,
                },
            )

    def clear(self) -> None:
        self.parent.execute_script(
            "const el=arguments[0]; el.focus();"
            "if (el.isContentEditable) el.textContent=''; else el.value='';"
            "el.dispatchEvent(new Event('input',{bubbles:true}));",
            self,
        )

    def send_keys(self, value: str) -> None:
        text = str(value)
        input_type = str(self.get_attribute("type") or "").lower()
        if input_type == "file":
            self.parent.set_file_input_files(self, text.splitlines())
            return
        self.parent.execute_script(
            "arguments[0].scrollIntoView({block:'center',inline:'center'}); arguments[0].focus();",
            self,
        )
        self.parent.execute_cdp_cmd("Input.insertText", {"text": text})


class _BridgeSwitchTo:
    def __init__(self, driver: "ChromeBridgeDriver") -> None:
        self.driver = driver

    def default_content(self) -> None:
        self.driver._frame_session_id = None
        self.driver._same_origin_frame_selector = None

    def frame(self, frame: ChromeBridgeElement) -> None:
        resolved = self.driver.bridge.request(
            "frames.resolve",
            {"tabId": self.driver.tab_id, "selector": frame.selector},
            timeout=patient(self.driver.bridge, 10.0),
        )
        self.driver._frame_session_id = resolved.get("sessionId")
        self.driver._same_origin_frame_selector = (
            frame.selector if resolved.get("sameOrigin") else None
        )


class ChromeBridgeDriver:
    """WebDriver-shaped adapter that controls an already-open Chrome via extension.

    New tabs open in the background. Input, screenshots and scripts go through
    the debugger for that tab. A user-requested show is a one-shot operation.
    """

    is_extension_bridge = True

    def __init__(
        self,
        bridge: ChromeBridge | None = None,
        tab_id: int | None = None,
        tab_group: str = DEFAULT_TAB_GROUP,
    ) -> None:
        self.bridge = bridge or get_chrome_bridge()
        self.tab_group = tab_group.strip() or DEFAULT_TAB_GROUP
        self._script_timeout = 15.0
        self._page_load_timeout = 30.0
        # A script outlived its timeout and could not be stopped (_terminate_execution).
        self._tab_frozen = False
        self._frame_session_id: str | None = None
        self._same_origin_frame_selector: str | None = None
        self.service = _BridgeService()
        self._modifier_mask = 0
        # Whether this tab is recording network traffic right now. It belongs to
        # the tab rather than to whoever reads the events, because the extension
        # keeps one capture per tab and a reader cannot tell from a payload
        # whether an empty result means "quiet page" or "nothing was recorded".
        self.events_subscribed = False
        if tab_id is None:
            # With the CPU pegged by other work (Unity/CUDA builds, 30.09.2026) the
            # extension answers late; a timed-out request leaves an orphan about:blank
            # behind. A longer wait costs nothing when the answer is fast.
            tab = self.bridge.request(
                "tabs.create",
                {"url": "about:blank", "group": self.tab_group, "active": False},
                timeout=float(os.environ.get("WSN_TAB_CREATE_TIMEOUT", "60")),
            )
        else:
            tab = self.bridge.request("tabs.get", {"tabId": int(tab_id)}, timeout=10.0)
            if tab.get("discarded") or tab.get("status") == "unloaded":
                raise ChromeBridgeError(
                    f"Chrome tab {tab_id} is discarded. Open a new background tab, "
                    "or ask the user to select that tab before attaching."
                )
        self.tab_id = int(tab["id"])
        self.actual_tab_group = tab.get("group")
        self.attach_timing = attach_debugger(self.bridge, self.tab_id, created=tab_id is None)
        self._start_capture()

    def _start_capture(self) -> None:
        """Record console and network from this tab's first navigation onwards.

        Capture has to be armed before the page it is meant to explain. The
        extension only records a request while ``Network.enable`` is on, so a
        subscription made when someone first asks for the network topic answers
        the question "why did this page misbehave" with "no requests were made" -
        a false premise, and the worst possible answer. The tab exists and is
        still blank here, which is the last moment before it can request
        anything; a tab claimed with ``tab_id`` starts recording from the claim,
        since traffic it made before that was never recorded by anyone.

        A failure to subscribe is not fatal: the tab is still usable without
        capture, and the network topic subscribes again when it is first read, so
        a bridge hiccup here costs history rather than the whole session.
        """
        try:
            self.subscribe_events(["console", "network"], timeout=patient(self.bridge, 10.0))
        except Exception as exc:
            LOGGER.warning(
                "Capturing events on tab %s failed: %s: %s",
                self.tab_id,
                type(exc).__name__,
                exc,
            )

    @property
    def switch_to(self) -> _BridgeSwitchTo:
        return _BridgeSwitchTo(self)

    @property
    def current_url(self) -> str:
        return str(self.bridge.request("tabs.get", {"tabId": self.tab_id})["url"])

    @property
    def title(self) -> str:
        return str(self.bridge.request("tabs.get", {"tabId": self.tab_id}).get("title") or "")

    def set_page_load_timeout(self, seconds: float) -> None:
        self._page_load_timeout = max(1.0, float(seconds))

    def set_script_timeout(self, seconds: float) -> None:
        self._script_timeout = max(1.0, float(seconds))

    def _command_timeout(self, extra: float = 0.0) -> float:
        # 15 s is the built-in default and may grow on a busy machine; another value is a caller's own limit.
        return patient(self.bridge, 15.0 + extra) if self._script_timeout == 15.0 else self._script_timeout + extra

    def activate_tab(self, *, foreground: bool = False) -> dict[str, Any]:
        """Show this tab once at the user's request."""
        if foreground is not True:
            raise ValueError("Showing a tab requires foreground: true.")
        return self.bridge.request(
            "cdp.send", {"tabId": self.tab_id, "method": "Page.bringToFront", "params": {}, "foreground": True},
            timeout=10.0,
        )

    def get(self, url: str) -> None:
        self.switch_to.default_content()
        self.bridge.request(
            "tabs.navigate",
            {"tabId": self.tab_id, "url": url},
            timeout=self._page_load_timeout,
        )

    def _argument_expression(self, value: Any) -> str:
        if isinstance(value, ChromeBridgeElement):
            if value.expression:
                return f"({value.expression})"
            reference = json.dumps(value.selector, ensure_ascii=False)
            if value.index:
                return f"document.querySelectorAll({reference})[{value.index}]"
            return f"document.querySelector({reference})"
        return json.dumps(value, ensure_ascii=False)

    def _wrap_script(
        self, script: str, args: tuple[Any, ...], asynchronous: bool, plain: bool = True
    ) -> str:
        # plain: DOM nodes in the result come back as {} (cdp/element_handles.PLAIN_RESULT_JS).
        arguments = ",".join(self._argument_expression(arg) for arg in args)
        plain_prefix = element_handles.PLAIN_RESULT_JS if plain else element_handles.RAW_RESULT_JS
        frame_prefix = ""
        frame_suffix = ""
        if self._same_origin_frame_selector:
            selector = json.dumps(self._same_origin_frame_selector)
            frame_prefix = (
                f"const __frame=globalThis.document.querySelector({selector});"
                "if(!__frame||!__frame.contentWindow) throw new Error('Frame is unavailable');"
                "const window=__frame.contentWindow, document=window.document, "
                "performance=window.performance, requestAnimationFrame=window.requestAnimationFrame.bind(window), "
                "cancelAnimationFrame=window.cancelAnimationFrame.bind(window);"
            )
        if asynchronous:
            return (
                "new Promise((__done,__reject)=>{try{"
                + plain_prefix
                + frame_prefix
                + f"const arguments=[{arguments},(__value)=>__done(__wsnPlain(__value))];"
                + f"(function(){{{script}}}).apply(window,arguments);"
                + frame_suffix
                + "}catch(__error){__reject(__error);}})"
            )
        return (
            "(()=>{"
            + plain_prefix
            + frame_prefix
            + f"const arguments=[{arguments}];"
            + f"return __wsnPlain((function(){{{script}}}).apply(window,arguments));"
            + frame_suffix
            + "})()"
        )

    def _evaluate(
        self,
        expression: str,
        *,
        await_promise: bool = True,
        return_by_value: bool = True,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        try:
            response = self.bridge.request(
                "cdp.send",
                {
                    "tabId": self.tab_id,
                    "sessionId": self._frame_session_id,
                    "method": "Runtime.evaluate",
                    "params": {
                        "expression": expression,
                        "awaitPromise": await_promise,
                        "returnByValue": return_by_value,
                        "userGesture": True,
                    },
                },
                timeout=timeout or self._command_timeout(),
            )
        except TimeoutError:
            self._terminate_execution()
            raise
        if response.get("exceptionDetails"):
            details = response["exceptionDetails"] or {}
            text = details.get("text") or "JavaScript evaluation failed"
            description: str | None = None
            try:
                description = (details.get("exception") or {}).get("description")
            except AttributeError:
                description = None
            location = ""
            line = details.get("lineNumber")
            column = details.get("columnNumber")
            if line is not None:
                try:
                    location = f" at line {int(line) + 1}"
                    if column is not None:
                        location += f":{int(column) + 1}"
                except (TypeError, ValueError):
                    location = ""
            detail = text
            if description and description != text:
                first_line = str(description).splitlines()[0][:300]
                detail = f"{text}: {first_line}{location}" if location else f"{text}: {first_line}"
            elif location:
                detail = f"{text}{location}"
            raise WebDriverException(detail)
        return response.get("result") or {}

    def _terminate_execution(self) -> None:
        """Stop a page script that outlived its timeout.

        Giving up the wait does not stop the script: a synchronous loop (for example
        reading innerText of every element on a large page) keeps the page's main
        thread busy, and every later command on that tab - another script, a click,
        a screenshot - queues behind it until the client gives up after minutes.
        Runtime.terminateExecution can interrupt V8 while the thread is busy, and
        does for a slow await. Measured on Chrome 158 (09.12.2026), a real endless
        loop is different: through chrome.debugger the terminate command itself
        never answers, so the tab is marked ``_tab_frozen`` and the session layer
        moves to a fresh tab (browser_tools._replace_frozen_tab). An older
        companion that refuses the method answers at once; that is not a freeze.
        """
        try:
            self.bridge.request(
                "cdp.send",
                {"tabId": self.tab_id, "sessionId": self._frame_session_id,
                 "method": "Runtime.terminateExecution", "params": {}},
                timeout=5.0,
            )
            self._tab_frozen = False
        except TimeoutError:
            self._tab_frozen = True
        except Exception:  # noqa: BLE001 - best effort; the timeout is reported either way
            pass

    def execute_script(self, script: str, *args: Any) -> Any:
        result = self._evaluate(self._wrap_script(script, args, False))
        return result.get("value")

    def execute_async_script(self, script: str, *args: Any) -> Any:
        try:
            result = self._evaluate(self._wrap_script(script, args, True), timeout=self._command_timeout(1.0))
        except TimeoutError as exc:
            raise TimeoutException(str(exc)) from exc
        return result.get("value")

    def execute_cdp_cmd(self, command: str, params: dict[str, Any], timeout=None) -> Any:
        # A screenshot of a tab that is not on screen is the one command whose
        # cost is set by the window manager rather than by the page. Measured on
        # this Chrome: about 70 ms while the browser window is being composited,
        # but tens of seconds - 25 s, 33 s, and once no answer at all - whenever
        # another window covers it, which is the normal state of affairs while
        # the user works elsewhere. The script timeout is far too short for that
        # and turns a slow picture into a failed call. An explicit caller timeout
        # overrides both: an awaited promise may wait on real user action (a human
        # solving a captcha), which 15 s of default patience would fail early.
        timeout = min(max(float(timeout), 1.0), 600.0) if timeout is not None else (
            SCREENSHOT_TIMEOUT if command == "Page.captureScreenshot" else self._command_timeout()
        )
        try:
            return self.bridge.request(
                "cdp.send",
                {
                    "tabId": self.tab_id,
                    "sessionId": self._frame_session_id,
                    "method": command,
                    "params": params,
                },
                timeout=timeout,
            )
        except TimeoutError as exc:
            if command == "Runtime.evaluate":
                # run_script / execute_js come through here: stop the script, or the
                # tab stays frozen and every later command queues behind it.
                self._terminate_execution()
            if command != "Page.captureScreenshot":
                raise
            # Same exception type, because callers above catch it by type; what
            # changes is that the message names the cause and a way out.
            raise TimeoutError(
                f"Chrome did not return a screenshot within {timeout:.0f}s. "
                "The surface capture stalled; this does not prove the page is broken. "
                "Try a viewport screenshot (background frame capture), or inspect "
                "page_elements/page_text. Never call show, activate or restore a window "
                "unless the user explicitly asks to see it."
            ) from exc

    def find_element(self, by: str, value: str) -> ChromeBridgeElement:
        if by not in {"css selector", "css"}:
            raise ValueError("Current Chrome bridge currently supports CSS selectors")
        exists = self.execute_script("return !!document.querySelector(arguments[0]);", value)
        if not exists:
            raise NoSuchElementException(f"No element matches selector: {value}")
        return ChromeBridgeElement(self, value)

    def select_option(self, selector: str, value: str) -> None:
        selected = self.execute_script(
            "const el=document.querySelector(arguments[0]), wanted=String(arguments[1]);"
            "if(!el) return false; const option=Array.from(el.options).find(o=>o.value===wanted)"
            "||Array.from(el.options).find(o=>o.text===wanted); if(!option)return false;"
            "el.value=option.value; el.dispatchEvent(new Event('input',{bubbles:true}));"
            "el.dispatchEvent(new Event('change',{bubbles:true})); return true;",
            selector,
            value,
        )
        if not selected:
            raise ValueError(f"No select option matches '{value}'")

    def set_file_input_files(self, target: "str | ChromeBridgeElement", paths: list[str]) -> None:
        element_handles.set_file_input_files(self, target, paths)

    def attach_files(self, element: ChromeBridgeElement, paths: list[str]) -> list[str]:
        return element_handles.attach_files(self, element, paths)

    def perform_key_events(self, events: list[dict[str, Any]]) -> None:
        modifiers = self._modifier_mask
        for event in events:
            if event["type"] == "pause":
                time.sleep(max(0.0, float(event.get("seconds", 0.0))))
                continue
            params, modifiers = cdp_key_event(event, modifiers)
            self.execute_cdp_cmd("Input.dispatchKeyEvent", params)
        self._modifier_mask = modifiers

    def get_screenshot_as_png(self) -> bytes:
        capture = self.bridge.request("capture.viewport", {"tabId": self.tab_id}, timeout=12.0)
        return base64.b64decode(capture["data"])

    def get_log(self, log_type: str) -> list[dict[str, Any]]:
        if log_type != "browser":
            return []
        return list(
            self.bridge.request("console.get", {"tabId": self.tab_id}, timeout=5.0) or []
        )

    def subscribe_events(
        self,
        domains: list[str] | tuple[str, ...] = ("console",),
        *,
        include_headers: bool = False,
        limits: dict[str, int] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Turn on console and/or network capture for this tab."""
        params: dict[str, Any] = {
            "tabId": self.tab_id,
            "domains": [str(domain).lower() for domain in domains],
            "include_headers": bool(include_headers),
        }
        if limits:
            params["limits"] = {str(key): int(value) for key, value in limits.items()}
        result = dict(self.bridge.request("events.subscribe", params, timeout=timeout) or {})
        # The extension answers with every domain the tab is capturing, not just
        # the ones this call asked for, so the flag follows the tab's real state.
        self.events_subscribed = "network" in (result.get("domains") or params["domains"])
        return result

    def get_events(
        self,
        *,
        kinds: list[str] | tuple[str, ...] | None = None,
        since_seq: int = 0,
        limit: int = 200,
        level: str | list[str] | None = None,
        contains: str | None = None,
        url_pattern: str | None = None,
        types: list[str] | tuple[str, ...] | None = None,
        only_errors: bool = False,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Drain captured events; filtering happens inside the extension."""
        params: dict[str, Any] = {
            "tabId": self.tab_id,
            "since_seq": int(since_seq),
            "limit": int(limit),
            "only_errors": bool(only_errors),
        }
        if kinds:
            params["kinds"] = [str(kind).lower() for kind in kinds]
        if level:
            params["level"] = level if isinstance(level, str) else [str(item) for item in level]
        if contains:
            params["contains"] = str(contains)
        if url_pattern:
            params["url_pattern"] = str(url_pattern)
        if types:
            params["types"] = [str(item) for item in types]
        return dict(self.bridge.request("events.get", params, timeout=timeout) or {})

    def clear_events(
        self,
        kinds: list[str] | tuple[str, ...] | None = None,
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"tabId": self.tab_id}
        if kinds:
            params["kinds"] = [str(kind).lower() for kind in kinds]
        return dict(self.bridge.request("events.clear", params, timeout=timeout) or {})

    def unsubscribe_events(
        self,
        domains: list[str] | tuple[str, ...] | None = None,
        *,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"tabId": self.tab_id}
        if domains:
            params["domains"] = [str(domain).lower() for domain in domains]
        result = dict(self.bridge.request("events.unsubscribe", params, timeout=timeout) or {})
        self.events_subscribed = "network" in (result.get("domains") or [])
        return result

    def get_network_body(self, request_id: str, *, timeout: float = 15.0) -> dict[str, Any]:
        """Fetch one response body; binary payloads come back as metadata only."""
        return dict(
            self.bridge.request(
                "network.body",
                {"tabId": self.tab_id, "requestId": str(request_id)},
                timeout=timeout,
            )
            or {}
        )

    def close_tab(self, *, timeout: float = 5.0) -> dict[str, Any]:
        """Detach and close the tab this driver owns.

        ``removed: false`` is not the same fact as "the tab is still open": the
        extension answers that way whenever ``chrome.tabs.remove`` throws, and
        the commonest reason for that is a tab the user closed by hand. A caller
        that wants to report a leak has to ask whether the tab is there, which is
        what :func:`browser_tools._tab_still_exists` is for.
        """
        try:
            return dict(
                self.bridge.request("tabs.remove", {"tabId": self.tab_id}, timeout=timeout) or {}
            )
        except Exception as exc:
            LOGGER.warning("Closing tab %s failed: %s: %s", self.tab_id, type(exc).__name__, exc)
            return {"removed": False, "id": self.tab_id}

    def quit(self) -> dict[str, Any]:
        """Detach the debugger; say whether it came off.

        Never raises - teardown may not take its caller down with it - so the
        outcome has to travel in the return value instead. A debugger left
        attached keeps the "is being debugged" banner on a tab the user has been
        given back, and only they can clear it, so ``error`` is how a caller
        learns to say so rather than reporting a clean detach over the top of it.

        ``detached`` is what the extension reported: ``False`` with no ``error``
        means there was nothing attached, which is a clean outcome, not a
        failure.
        """
        try:
            answer = self.bridge.request(
                "debugger.detach", {"tabId": self.tab_id}, timeout=5.0
            )
        except Exception as exc:
            LOGGER.warning(
                "Detaching the debugger from tab %s failed: %s: %s",
                self.tab_id,
                type(exc).__name__,
                exc,
            )
            return {
                "detached": False,
                "id": self.tab_id,
                "error": f"{type(exc).__name__}: {exc}",
            }
        result = dict(answer or {})
        result.setdefault("id", self.tab_id)
        result["detached"] = bool(result.get("detached"))
        return result


def close_current_chrome_tabs(
    tab_ids: Sequence[int],
    *,
    include_pinned: bool = False,
    include_claimed: bool = False,
    wait_seconds: float = 1.0,
) -> dict[str, Any]:
    """Close named tabs in the user's Chrome and report each one's fate.

    Until this existed the only tab the server could close was one it had opened
    itself: ``close`` on an attached tab detaches and leaves it, which is right
    for a tab handed back but leaves an agent asked to tidy up with nothing to do
    it with. The extension has always been able to remove any tab by id, so the
    gap was only ever on this side.

    Closing someone's tab cannot be undone, so the ids are the caller's to name -
    there is deliberately no "close everything" here. Two kinds are skipped:

    * pinned tabs, unless the caller passes ``include_pinned``;
    * tabs another agent is driving. ``include_claimed`` is accepted for
      compatibility and cannot override another client's claim.

    ``removed: false`` from the extension settles nothing on its own - it answers
    that way whenever ``chrome.tabs.remove`` throws, and a tab the user closed by
    hand throws - so each outcome is decided against a fresh tab list rather than
    against the acknowledgement.
    """
    bridge = get_chrome_bridge()
    status = bridge.status(wait_seconds)
    requested: list[int] = []
    skipped: list[dict[str, Any]] = []
    for raw in tab_ids or []:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            skipped.append({"tab_id": raw, "reason": "not a tab id"})
            continue
        if value not in requested:
            requested.append(value)

    if not status["connected"]:
        return {**status, "requested": requested, "closed": [], "failed": [],
                "skipped": skipped}

    listing = list_current_chrome_tabs(0.0)
    known = {
        tab.get("id"): tab
        for tab in (listing.get("tabs") or [])
        if isinstance(tab, dict)
    }

    targets: list[int] = []
    for tab_id in requested:
        tab = known.get(tab_id)
        if tab is None:
            # Already gone is the outcome the caller asked for, not a failure.
            skipped.append({"tab_id": tab_id, "reason": "no such tab",
                            "already_gone": True})
            continue
        if tab.get("pinned") and not include_pinned:
            skipped.append({
                "tab_id": tab_id,
                "reason": "pinned; pass include_pinned to close it anyway",
                "title": tab.get("title"),
                "url": tab.get("url"),
            })
            continue
        if tab.get("driven_by") and not tab.get("driven_by_me"):
            skipped.append({
                "tab_id": tab_id,
                "reason": f"another agent is driving this tab ({tab['driven_by']})",
                "title": tab.get("title"),
                "url": tab.get("url"),
            })
            continue
        targets.append(tab_id)

    from web_search_neo import tab_close as _tab_close
    # A remove that raced the tab's own navigation still lists the tab right
    # after; those are retried once here, and the outcome below is still
    # decided against the fresh tab list rather than the acknowledgement.
    still_open = _tab_close.close_with_retry(
        lambda tab_id: bridge.request("tabs.remove", {"tabId": tab_id}, timeout=5.0),
        lambda: {
            tab.get("id") for tab in (list_current_chrome_tabs(0.0).get("tabs") or [])
            if isinstance(tab, dict)
        },
        targets,
    )
    closed: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for tab_id in targets:
        entry = {
            "tab_id": tab_id,
            "title": (known.get(tab_id) or {}).get("title"),
            "url": (known.get(tab_id) or {}).get("url"),
        }
        (failed if tab_id in still_open else closed).append(
            {**entry, "reason": "Chrome did not close it"} if tab_id in still_open else entry
        )

    return {
        **status,
        "requested": requested,
        "closed": closed,
        "failed": failed,
        "skipped": skipped,
        "tabs_left": len(still_open),
    }


def list_current_chrome_tabs(wait_seconds: float = 1.0) -> dict[str, Any]:
    """Every normal tab in the user's Chrome, with the ones already driven marked.

    The mark is the point. This list is what an agent reads before it picks a tab
    to attach to, and until the claim register was visible from here the only way
    to learn that another agent held tab 42 was to ask for it and be refused -
    after which the sensible move (pick a different one) needed this same list
    again, still unmarked. ``driven_by`` names the holder; ``driven_by_me`` tells
    a tab this server already owns from a stranger's.
    """
    bridge = get_chrome_bridge()
    status = bridge.status(wait_seconds)
    if not status["connected"]:
        return {**status, "tabs": []}
    tabs = bridge.request("tabs.list", timeout=10.0)
    if not isinstance(tabs, list):
        # Whatever the companion answered is the caller's to see; marking it up
        # is an improvement, not a filter, and must not turn an odd answer into
        # an exception from a listing call.
        return {**status, "tabs": tabs}
    claims = {
        claim.get("tab_id"): claim
        for claim in (status.get("daemon") or {}).get("claims") or []
    }
    marked = []
    for tab in tabs:
        if not isinstance(tab, dict):
            marked.append(tab)
            continue
        claim = claims.get(tab.get("id"))
        marked.append(
            tab
            if claim is None
            else {
                **tab,
                "driven_by": claim.get("holder"),
                "driven_by_me": bool(claim.get("mine")),
                "driven_for_seconds": claim.get("held_seconds"),
            }
        )
    return {**status, "tabs": marked}


atexit.register(_bridge.shutdown)
