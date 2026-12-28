"""Command-line MCP client for Web Search Neo over stdio.

Lets agents and scripts that have no MCP connector drive the server the same way an MCP host would:
it launches ``main.py`` as a child process, performs the MCP handshake and calls ``web_info`` /
``web_action``. Browser sessions live inside the server process, so multi-step work (open a page,
type, wait for a result, grab a screenshot) runs as one ``run`` script against one server.

Usage:
  python scripts/mcp_cli.py call web_info '{}'
  python scripts/mcp_cli.py call web_action '{"actions":[{"action":"search","query":"mcp"}]}'
  python scripts/mcp_cli.py run steps.json --out-dir out/
  python scripts/mcp_cli.py run - < steps.json

Persistent mode - one server process kept alive between calls, so sessions survive
and a call costs a round trip instead of a ~12 s cold start:
  python scripts/mcp_cli.py serve [--port 47811] [--out-dir out/] [--idle-timeout 1800]
  python scripts/mcp_cli.py send web_action '{"actions":[...]}' [--port 47811]
  python scripts/mcp_cli.py send web_info @request.json          (@file reads the JSON from a file)
  python scripts/mcp_cli.py repl                                 (one "tool json" per line)
  python scripts/mcp_cli.py stop
The daemon listens on 127.0.0.1 only and answers only callers that present the
random token it writes to ~/.web-search-neo/cli-<port>.token (readable by you
only); images go to --out-dir (default ./downloads/cli) and are named in the answer.

A ``run`` script is a JSON list of steps:
  {"tool": "web_action", "args": {...}}            one tool call
  {"tool": "web_info", "args": {"topic": "..."}}   one read
  {"sleep": 5}                                     wait N seconds
  {"until": {"tool": "web_info", "args": {...},    repeat a call until its text contains
             "contains": "text", "not_contains": "...", "timeout": 180, "interval": 5}}
  A tool step may add "write_value_to": "file" / "append_value_to": "file" to store the ``value`` of its
  last action that returned one (e.g. a run_script return), and "quiet": true to skip printing the result.
Image content returned by a tool (for example the ``screenshot`` topic) is written to ``--out-dir``
as numbered PNG files; the text part of every result is printed to stdout.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import math
import os
from pathlib import Path
import secrets
import socket
import socketserver
import subprocess
import sys
import threading
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROTOCOL_VERSION = "2025-03-26"


def _server_python() -> str:
    venv = ROOT / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    return str(venv) if venv.exists() else sys.executable


class StdioClient:
    """Minimal JSON-RPC over newline-delimited stdio, enough for tools/list and tools/call."""

    def __init__(self) -> None:
        executable = _server_python()
        env = dict(os.environ)
        if sys.platform == "win32":
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from web_search_neo.shim_bypass import background_python
            executable = background_python(env, executable)
        self._proc = subprocess.Popen(
            [executable, str(ROOT / "main.py")],
            env=env,
            cwd=str(ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self._next_id = 0
        try:
            self._request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "web-search-neo-cli", "version": "1.0"},
            })
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except BaseException:
            self._proc.kill()  # a failed handshake must not leave the server child behind
            raise

    def _send(self, message: dict) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def _request(self, method: str, params: dict) -> dict:
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        assert self._proc.stdout is not None
        while True:
            line = self._proc.stdout.readline()
            if not line:
                raise RuntimeError("server closed stdout (check the server log for the reason)")
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            # Server-initiated notifications and requests are ignored; only our response matters.
            if message.get("id") == request_id and ("result" in message or "error" in message):
                if "error" in message:
                    raise RuntimeError(json.dumps(message["error"], ensure_ascii=False))
                return message["result"]

    def call(self, tool: str, args: dict) -> dict:
        return self._request("tools/call", {"name": tool, "arguments": args})

    def close(self) -> None:
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
            self._proc.wait(timeout=10)
        except Exception:
            self._proc.kill()


class Output:
    def __init__(self, out_dir: Path | None) -> None:
        self._dir = out_dir
        self._count = 0
        if out_dir:
            out_dir.mkdir(parents=True, exist_ok=True)

    def text_of(self, result: dict) -> str:
        return "\n".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")

    def emit(self, result: dict) -> str:
        text = self.text_of(result)
        if text:
            print(text)
        for content in result.get("content", []):
            if content.get("type") != "image":
                continue
            self._count += 1
            if not self._dir:
                print(f"[image {self._count}: {content.get('mimeType')} — pass --out-dir to save it]")
                continue
            path = self._dir / f"image_{self._count:02d}.png"
            path.write_bytes(base64.b64decode(content.get("data", "")))
            print(f"[image saved: {path}]")
        if result.get("isError"):
            print("[tool reported an error]")
        return text


def _run_until(client: StdioClient, output: Output, spec: dict) -> None:
    deadline = time.monotonic() + float(spec.get("timeout", 180))
    interval = float(spec.get("interval", 5))
    contains, not_contains = spec.get("contains"), spec.get("not_contains")
    while True:
        result = client.call(spec["tool"], spec.get("args", {}))
        text = output.text_of(result)
        ok = (contains is None or contains in text) and (not_contains is None or not_contains not in text)
        if ok or time.monotonic() >= deadline:
            output.emit(result)
            if not ok:
                print(f"[until: timed out after {spec.get('timeout', 180)} s]")
            return
        time.sleep(interval)


def _action_value(text: str) -> Any:
    """``value`` of the last action result that has one (run_script and similar), or None.

    A step often clicks or types before its run_script, so the value is not always in the first result.
    """
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return None
    results = payload.get("results") if isinstance(payload, dict) else None
    for result in reversed(results or []):
        value = (result.get("data") or {}).get("value")
        if value is not None:
            return value
    return None


def _store_value(step: dict, text: str) -> None:
    # A big run_script value comes in windows (max_chars, offset -> next_offset), so large payloads
    # (a generated image as base64) can be fetched by consecutive steps and reassembled here.
    target = step.get("append_value_to") or step.get("write_value_to")
    if not target:
        return
    value = _action_value(text)
    if value is None:
        print(f"[no value to store in {target}]")
        return
    chunk = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    mode = "a" if "append_value_to" in step else "w"
    with open(target, mode, encoding="utf-8") as handle:
        handle.write(chunk)
    print(f"[{'appended' if mode == 'a' else 'wrote'} {len(chunk)} chars to {target}]")


def run_steps(steps: list[dict], out_dir: Path | None, quiet: bool = False) -> int:
    client = StdioClient()
    output = Output(out_dir)
    try:
        for index, step in enumerate(steps, 1):
            print(f"--- step {index}: {json.dumps(step, ensure_ascii=False)[:160]}")
            if "sleep" in step:
                time.sleep(float(step["sleep"]))
            elif "until" in step:
                _run_until(client, output, step["until"])
            else:
                result = client.call(step["tool"], step.get("args", {}))
                text = output.text_of(result) if quiet or step.get("quiet") else output.emit(result)
                _store_value(step, text)
        return 0
    finally:
        client.close()


DEFAULT_PORT = 47811


def _token_path(port: int) -> Path:
    return Path.home() / ".web-search-neo" / f"cli-{port}.token"


def _restrict_to_owner(path: Path) -> str | None:
    """Make ``path`` readable by the current user only; the problem text if that failed."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
            return None
        except OSError as exc:
            return str(exc)
    user = os.environ.get("USERNAME") or getpass.getuser()
    domain = os.environ.get("USERDOMAIN")
    account = f"{domain}\\{user}" if domain else user
    try:
        result = subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", f"{account}:F"],
                                capture_output=True, encoding="oem", errors="replace", timeout=30,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError) as exc:
        return f"icacls could not run: {type(exc).__name__}: {exc}"
    if result.returncode == 0:
        return None
    return (result.stderr or result.stdout).strip() or f"icacls exited with code {result.returncode}"


TOKEN_REPLACE_ATTEMPTS = 3


def _write_token(port: int) -> str:
    """A fresh token, written atomically to a file only this user can read.

    The port was bound before this runs, so a token file already there belongs to
    a daemon that is no longer listening: it is replaced, never shared. Any failure
    removes the temporary file - a half-written secret is never left next to the
    token - and a ``PermissionError`` on the replace (Windows: a reader or an
    antivirus holding the old file for a moment) is retried before it is raised.
    """
    token = secrets.token_urlsafe(32)
    path = _token_path(port)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        # Empty first, private next, the secret last: the token is never on disk under
        # the folder's inherited permissions, not even for a moment.
        os.close(os.open(str(temporary), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
        problem = _restrict_to_owner(temporary)
        if problem:
            raise RuntimeError(f"could not make the token file private ({problem})")
        with open(temporary, "w", encoding="utf-8") as handle:
            handle.write(token)
        for attempt in range(1, TOKEN_REPLACE_ATTEMPTS + 1):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == TOKEN_REPLACE_ATTEMPTS:
                    raise
                time.sleep(0.2 * attempt)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return token


def _remove_token(port: int, token: str) -> None:
    """Remove the token file, but only if it is still ours."""
    path = _token_path(port)
    try:
        if path.read_text(encoding="utf-8").strip() == token:
            path.unlink()
    except OSError:
        pass


def _content_parts(result: dict, out_dir: Path, counter: list[int]) -> list[dict]:
    """Text as text (JSON decoded when it is JSON), images written to files."""
    parts: list[dict] = []
    for content in result.get("content", []):
        if content.get("type") == "text":
            text = content.get("text", "")
            try:
                parts.append({"type": "json", "value": json.loads(text)})
            except json.JSONDecodeError:
                parts.append({"type": "text", "text": text})
        elif content.get("type") == "image":
            counter[0] += 1
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / f"image_{int(time.time())}_{counter[0]:03d}.png"
            path.write_bytes(base64.b64decode(content.get("data", "")))
            parts.append({"type": "image", "file": str(path), "mime": content.get("mimeType")})
    return parts


def serve(port: int, out_dir: Path, idle_timeout: float, *, in_process: bool = False) -> int:
    """Keep one server alive and answer one JSON request per TCP connection.

    Order matters: the port is bound first (a busy port is an error, and on
    Windows nobody else can bind it after us), then the token is written, then
    the MCP server child is started - and every step is undone if a later one
    fails, so neither a stray token nor a child process outlives the daemon.
    """
    token = ""
    client = None
    lock = threading.Lock()
    counter = [0]
    activity_lock = threading.Lock()
    last_used = time.monotonic()
    active = 0
    stopping = threading.Event()

    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            nonlocal active, last_used
            try:
                request = json.loads(self.rfile.readline(64 * 1024 * 1024).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return  # not ours (an HTTP probe, garbage): no answer at all
            if not isinstance(request, dict) or not secrets.compare_digest(
                    str(request.get("token", "")).encode("utf-8"), token.encode("utf-8")):
                self.wfile.write(b'{"error": "bad token"}\n')
                return
            started = time.monotonic()
            with activity_lock:
                if stopping.is_set():
                    self.wfile.write(b'{"error": "daemon is stopping"}\n')
                    return
                if request.get("op") == "ping":
                    self.wfile.write(json.dumps({"ready": True, "pid": os.getpid()}).encode() + b"\n")
                    return
                active += 1
            answer: dict[str, Any]
            try:
                if request.get("op") == "stop":
                    answer = {"stopped": True}
                    stopping.set()
                else:
                    with lock:
                        assert client is not None
                        result = client.call(str(request["tool"]), request.get("args") or {})
                    answer = {"isError": bool(result.get("isError")),
                              "content": _content_parts(result, out_dir, counter)}
            except Exception as exc:
                answer = {"error": f"{type(exc).__name__}: {exc}"}
            try:
                answer["elapsed_ms"] = round((time.monotonic() - started) * 1000)
                self.wfile.write((json.dumps(answer, ensure_ascii=False) + "\n").encode("utf-8"))
            finally:
                with activity_lock:
                    active -= 1
                    last_used = time.monotonic()

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        allow_reuse_address = False

        def server_bind(self) -> None:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows: no second listener on our port
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    try:
        server = Server(("127.0.0.1", port), Handler)
    except OSError as exc:
        print(f"Port {port} is not free ({exc}); is a daemon already running? "
              f"Use --port, or `mcp_cli.py stop --port {port}`.", file=sys.stderr, flush=True)
        return 2
    serving = False
    try:
        token = _write_token(port)
        if in_process:
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from web_search_neo.cli_runtime import LocalClient
            client = LocalClient()
        else:
            client = StdioClient()
        last_used = time.monotonic()
        threading.Thread(target=server.serve_forever, daemon=True).start()
        serving = True
        idle_policy = f"{idle_timeout:g}s idle timeout" if idle_timeout else "idle shutdown disabled"
        print(f"READY {port} (token in {_token_path(port)}, {idle_policy})", flush=True)
        while not stopping.is_set():
            with activity_lock:
                candidate = last_used if idle_timeout and not active and time.monotonic() - last_used >= idle_timeout else None
            if candidate is not None:
                # A background macro job lives in the server child: idling out would kill it mid-run.
                busy = client.busy() if in_process else _jobs_running(client, lock)
                with activity_lock:
                    if not active and last_used == candidate:
                        if busy:
                            # Recheck soon after a long macro or session expires.
                            last_used = time.monotonic() - max(0, idle_timeout - 60)
                        else:
                            stopping.set()
                            print(f"Idle for {idle_timeout:g}s, stopping. Use --idle-timeout 0 to stay up.", flush=True)
            stopping.wait(min(idle_timeout, 1.0) if idle_timeout else 1.0)
    finally:
        if serving:
            server.shutdown()
        server.server_close()
        if client is not None:
            client.close()
        if token:
            _remove_token(port, token)
    return 0


def _jobs_running(client: "StdioClient | None", lock: threading.Lock) -> bool:
    """True while the server child still runs a background macro job (op='jobs')."""
    if client is None:
        return False
    if not lock.acquire(blocking=False):
        return True
    try:
        result = client.call("web_action", {"actions": [{"action": "macro", "op": "jobs"}]})
        text = next((part.get("text", "") for part in result.get("content", []) if part.get("type") == "text"), "{}")
        jobs = (json.loads(text).get("results") or [{}])[0].get("data", {}).get("jobs", [])
        return any(job.get("state") in ("starting", "running", "waiting") for job in jobs)
    except Exception:
        return False
    finally:
        lock.release()


def send(port: int, request: dict, timeout: float = 600.0) -> dict:
    missing = f"No daemon on port {port}. Run `python scripts/mcp_cli.py serve --port {port} --idle-timeout 0`."
    try:
        token = _token_path(port).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SystemExit(missing) from exc
    payload = json.dumps({**request, "token": token}, ensure_ascii=False) + "\n"
    try:
        connection = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    except ConnectionRefusedError as exc:
        raise SystemExit(missing) from exc
    with connection:
        connection.sendall(payload.encode("utf-8"))
        buffer = b""
        while not buffer.endswith(b"\n"):
            chunk = connection.recv(1 << 20)
            if not chunk:
                break
            buffer += chunk
    return json.loads(buffer.decode("utf-8"))


def _send_arguments(tool: str, args: dict) -> dict:
    """Translate the send process's environment into per-action parameters."""
    try:
        seconds = float(os.environ["WSN_ATTACH_TIMEOUT"])
    except (KeyError, ValueError):
        return args
    actions = args.get("actions")
    if tool != "web_action" or not math.isfinite(seconds) or not isinstance(actions, list):
        return args
    seconds = min(max(seconds, 5), 600)
    supported = {"open", "attach", "attach_tab", "reattach"}
    updated = []
    for step in actions:
        if isinstance(step, dict):
            keys = ("action",) if "action" in step else ("type", "name", "tool", "command", "op", "operation", "method")
            if any(str(step.get(key, "")).strip().lower() in supported for key in keys):
                step = {"attach_timeout_seconds": seconds, **step}
        updated.append(step)
    return {**args, "actions": updated}


def _arguments(text: str) -> dict:
    return json.loads(Path(text[1:]).read_text(encoding="utf-8") if text.startswith("@") else text)


def _print_answer(answer: dict) -> int:
    print(json.dumps(answer, ensure_ascii=False, indent=1))
    return 1 if answer.get("error") or answer.get("isError") else 0


def _value(text: str) -> object:
    """A --var value: JSON when it parses (numbers, lists, null), else the text itself; @file reads a file."""
    if text.startswith("@"):
        return Path(text[1:]).read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except ValueError:
        return text


def macro_request(ns: argparse.Namespace) -> dict:
    """The web_action call behind `mcp_cli.py macro ...`, so nobody hand-escapes JSON for a run."""
    action: dict = {"action": "macro", "op": "run_steps" if ns.op == "steps" else ns.op}
    variables: dict = {}
    if ns.vars:
        variables.update(_arguments("@" + ns.vars))
    for item in ns.var or []:
        key, sep, raw = item.partition("=")
        if not sep:
            raise SystemExit(f"--var needs name=value, got {item!r}")
        variables[key] = _value(raw)
    if ns.op == "steps":
        action["steps"] = _arguments("@" + ns.target)
    elif ns.op in ("job", "cancel"):
        action["job_id"] = ns.target
    elif ns.target:
        action["name"] = ns.target
    for key, value in (("variables", variables), ("background", ns.background), ("session_id", ns.session),
                       ("project_root", ns.project_root), ("wait_seconds", ns.wait), ("timeout_seconds", ns.timeout_run)):
        if value:
            action[key] = value
    return {"tool": "web_action", "args": {"actions": [action], "summary": ns.summary}}


def _print_macro(answer: dict) -> int:
    """Print the macro's own answer (not the transport envelope) when there is one."""
    try:
        data = answer["content"][0]["value"]["results"][0]
        shown = data.get("data", data)
        print(json.dumps(shown, ensure_ascii=False, indent=1))
        return 0 if data.get("success") and shown.get("success", True) is not False else 1
    except (KeyError, IndexError, TypeError, AttributeError):
        return _print_answer(answer)


def repl(port: int) -> int:
    print("tool json   (web_info {...} / web_action {...}); empty line or 'quit' ends", flush=True)
    for line in sys.stdin:
        line = line.strip()
        if not line or line in {"quit", "exit"}:
            break
        tool, _, raw = line.partition(" ")
        try:
            _print_answer(send(port, {"tool": tool, "args": _arguments(raw or "{}")}))
        except (ValueError, OSError) as exc:
            print(f"[{type(exc).__name__}: {exc}]")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    call = sub.add_parser("call", help="one tool call")
    call.add_argument("tool", choices=["web_info", "web_action"])
    call.add_argument("args", nargs="?", default="{}", help="JSON arguments")
    call.add_argument("--out-dir", type=Path)
    run = sub.add_parser("run", help="run a JSON list of steps in one server process")
    run.add_argument("script", help="path to the steps JSON, or - for stdin")
    run.add_argument("--out-dir", type=Path)
    daemon = sub.add_parser("serve", help="keep one server alive for send/repl")
    daemon.add_argument("--in-process", action=argparse.BooleanOptionalAction,
                        default=Path(sys.prefix).resolve() == (ROOT / ".venv").resolve(),
                        help="run tools in this process (default inside the WSN venv)")
    daemon.add_argument("--port", type=int, default=DEFAULT_PORT)
    daemon.add_argument("--out-dir", type=Path, default=ROOT / "downloads" / "cli")
    idle = daemon.add_mutually_exclusive_group()
    idle.add_argument("--idle-timeout", type=float, help="idle limit in seconds (default: 1800, 0 = never)")
    idle.add_argument("--idle-minutes", type=float, help="legacy idle limit in minutes")
    one = sub.add_parser("send", help="one call to a running daemon")
    one.add_argument("tool", choices=["web_info", "web_action"])
    one.add_argument("args", nargs="?", default="{}", help="JSON arguments, or @file")
    one.add_argument("--port", type=int, default=DEFAULT_PORT)
    one.add_argument("--timeout", type=float, default=600.0)
    loop = sub.add_parser("repl", help="interactive calls to a running daemon")
    loop.add_argument("--port", type=int, default=DEFAULT_PORT)
    halt = sub.add_parser("stop", help="stop a running daemon")
    halt.add_argument("--port", type=int, default=DEFAULT_PORT)
    mac = sub.add_parser("macro", help="run or check a macro through a running daemon (no JSON to escape)",
                         description="mcp_cli.py macro run NAME --var key=value --background | "
                                     "macro steps FILE.json | macro job JOB_ID --wait 60 | macro jobs | "
                                     "macro cancel JOB_ID | macro validate|preview|show NAME | macro list")
    mac.add_argument("op", choices=["run", "steps", "job", "jobs", "cancel", "validate", "preview", "show", "list"])
    mac.add_argument("target", nargs="?", default=None, help="macro name, steps file, or job id")
    mac.add_argument("--var", action="append", help="name=value (JSON if it parses; @file reads a file)")
    mac.add_argument("--vars", help="JSON file with variables")
    mac.add_argument("--background", action="store_true", help="start as a background job")
    mac.add_argument("--session", help="point every step at this session_id")
    mac.add_argument("--project-root", help="project store ('auto' or a path)")
    mac.add_argument("--wait", type=float, default=0.0, help="op job: seconds to wait for the end")
    mac.add_argument("--timeout-run", type=float, default=None, help="bound the whole run, seconds")
    mac.add_argument("--summary", choices=["full", "min"], default="full")
    mac.add_argument("--port", type=int, default=DEFAULT_PORT)
    mac.add_argument("--timeout", type=float, default=3600.0, help="socket timeout, seconds")
    ns = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    if ns.command == "serve":
        seconds = ns.idle_timeout
        if seconds is None:
            seconds = 1800 if ns.idle_minutes is None else ns.idle_minutes * 60
        if not math.isfinite(seconds) or seconds < 0:
            daemon.error("idle timeout must be a nonnegative finite number")
        return serve(ns.port, ns.out_dir, seconds, in_process=ns.in_process)
    if ns.command == "send":
        args = _send_arguments(ns.tool, _arguments(ns.args))
        return _print_answer(send(ns.port, {"tool": ns.tool, "args": args}, ns.timeout))
    if ns.command == "repl":
        return repl(ns.port)
    if ns.command == "stop":
        return _print_answer(send(ns.port, {"op": "stop"}))
    if ns.command == "macro":
        return _print_macro(send(ns.port, macro_request(ns), ns.timeout))

    if ns.command == "call":
        return run_steps([{"tool": ns.tool, "args": json.loads(ns.args)}], ns.out_dir)
    raw = sys.stdin.read() if ns.script == "-" else Path(ns.script).read_text(encoding="utf-8")
    return run_steps(json.loads(raw), ns.out_dir)


if __name__ == "__main__":
    raise SystemExit(main())
