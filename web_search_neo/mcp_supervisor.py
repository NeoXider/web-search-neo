"""Keep one MCP stdio session alive while the server code underneath is replaced.

The hub connects once to this process and keeps that pipe open. The parent talks
JSON-RPC to the real server, a child process, and when the child exits with the
restart code after installing an update the parent starts a fresh child on the
new files, replays the saved initialize handshake, re-sends requests that were
still waiting for an answer and tells the client the tool list changed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

SUPERVISOR_ENV = "WEB_SEARCH_NEO_MCP_SUPERVISOR"
RESTART_CODE = 75
LIST_CHANGED = b'{"jsonrpc":"2.0","method":"notifications/tools/list_changed","params":{}}\n'
_DISABLED = {"0", "false", "off", "no"}


def _truthy(name: str, default: str = "") -> bool:
    return os.environ.get(name, default).strip().lower() not in _DISABLED | {""}


def _log(message: str) -> None:
    stream = getattr(sys, "stderr", None)
    if stream is None:
        return
    try:
        stream.write(f"[web-search-neo supervisor] {message}\n")
        stream.flush()
    except Exception:
        pass


def _parse(line: bytes) -> dict[str, Any] | None:
    try:
        value = json.loads(line.decode("utf-8", errors="replace"))
    except Exception:
        return None
    return value if isinstance(value, dict) else None


class McpSupervisor:
    """Proxy a stdio MCP session to a restartable worker process."""

    def __init__(
        self,
        version: str = "",
        *,
        worker_command: list[str] | None = None,
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
        stdin: Any | None = None,
        stdout: Any | None = None,
    ) -> None:
        from web_search_neo import auto_update

        self.version = version
        self.root = Path(cwd) if cwd is not None else (
            auto_update.checkout_root() or Path(__file__).resolve().parents[1]
        )
        from web_search_neo.shim_bypass import background_python

        self.env = dict(env if env is not None else os.environ)
        self.worker_command = list(
            worker_command or [background_python(self.env), "-m", "web_search_neo.main"]
        )
        self.env[auto_update.WORKER_ENV] = "1"
        if not self.env.get("PYTHONPATH"):
            self.env["PYTHONPATH"] = str(self.root)
        self.stdin = stdin if stdin is not None else sys.stdin.buffer
        self.stdout = stdout if stdout is not None else sys.stdout.buffer
        self._out_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._worker: subprocess.Popen[bytes] | None = None
        self._generation = 0
        self._pending: dict[Any, bytes] = {}
        self._initialize_line: bytes | None = None
        self._initialize_id: Any = None
        self._initialized_line: bytes | None = None
        self._initialized_seen = False
        self._swallow_id: Any = None
        self._swallow_count = 0
        self._client_eof = threading.Event()

    def _write_client(self, raw: bytes) -> None:
        with self._out_lock:
            try:
                self.stdout.write(raw)
                self.stdout.flush()
            except Exception:
                pass

    def _write_worker(self, raw: bytes) -> bool:
        with self._state_lock:
            proc = self._worker
        if proc is None or proc.stdin is None:
            return False
        try:
            proc.stdin.write(raw)
            proc.stdin.flush()
            return True
        except Exception:
            return False

    def _spawn_worker(self, *, replay: bool) -> None:
        stderr_target = None if getattr(sys, "stderr", None) is not None else subprocess.DEVNULL
        proc = subprocess.Popen(
            self.worker_command,
            cwd=str(self.root),
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr_target,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with self._state_lock:
            self._worker = proc
            self._generation += 1
            generation = self._generation
            init_line = self._initialize_line
            notif_line = self._initialized_line
            pending = list(self._pending.values())
            if replay and init_line is not None:
                self._swallow_id = self._initialize_id
                self._swallow_count = 1
            else:
                self._swallow_id = None
                self._swallow_count = 0
        threading.Thread(
            target=self._read_worker,
            args=(proc, generation),
            daemon=True,
            name="web-search-neo-mcp-worker-out",
        ).start()
        if replay:
            lines = ([init_line] if init_line is not None else [])
            lines += ([notif_line] if notif_line is not None else [])
            lines += pending
            for line in lines:
                self._write_worker(line)
        _log(f"worker started pid={proc.pid}")

    def _read_worker(self, proc: subprocess.Popen[bytes], generation: int) -> None:
        stream = proc.stdout
        if stream is None:
            return
        while True:
            try:
                line = stream.readline()
            except Exception:
                return
            if not line:
                return
            swallow = False
            with self._state_lock:
                if generation != self._generation:
                    return
                obj = _parse(line)
                if (
                    self._swallow_count
                    and obj is not None
                    and "id" in obj
                    and obj.get("id") == self._swallow_id
                    and ("result" in obj or "error" in obj)
                ):
                    self._swallow_count -= 1
                    swallow = True
                if (
                    not swallow
                    and obj is not None
                    and "id" in obj
                    and ("result" in obj or "error" in obj)
                ):
                    self._pending.pop(obj.get("id"), None)
            if not swallow:
                self._write_client(line)

    def _read_client(self) -> None:
        stream = self.stdin
        while True:
            try:
                line = stream.readline()
            except Exception:
                break
            if not line:
                self._client_eof.set()
                return
            if isinstance(line, str):
                line = line.encode("utf-8")
            obj = _parse(line)
            method = obj.get("method") if obj is not None else None
            has_id = obj is not None and "id" in obj
            with self._state_lock:
                if obj is not None and method == "initialize" and has_id:
                    self._initialize_line = line
                    self._initialize_id = obj.get("id")
                elif method == "notifications/initialized":
                    self._initialized_line = line
                    self._initialized_seen = True
                if has_id and method is not None and obj is not None:
                    self._pending[obj.get("id")] = line
            self._write_worker(line)

    def _stop_worker(self, proc: subprocess.Popen[bytes] | None) -> None:
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except Exception:
                pass
        try:
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=3.0)
            except Exception:
                pass

    def _restart_worker(self, reason: str) -> None:
        with self._state_lock:
            old = self._worker
            self._pending.clear()
        self._stop_worker(old)
        _log(f"restarting worker ({reason})")
        self._spawn_worker(replay=True)
        if self._initialized_seen:
            self._write_client(LIST_CHANGED)

    def run(self) -> int:
        self._spawn_worker(replay=False)
        threading.Thread(
            target=self._read_client,
            daemon=True,
            name="web-search-neo-mcp-client-in",
        ).start()
        try:
            while True:
                with self._state_lock:
                    proc = self._worker
                if proc is None:
                    return 1
                code = proc.poll()
                if code is not None:
                    if code == RESTART_CODE and not self._client_eof.is_set():
                        self._restart_worker("worker asked for updated code")
                        continue
                    if code == RESTART_CODE:
                        return 0
                    if code != 0:
                        _log(f"worker exited with code {code}")
                    return code
                if self._client_eof.is_set():
                    self._stop_worker(proc)
                    return 0
                time.sleep(0.05)
        except KeyboardInterrupt:
            return 130
        finally:
            with self._state_lock:
                proc = self._worker
            self._stop_worker(proc)

    def close(self) -> None:
        with self._state_lock:
            proc = self._worker
        self._stop_worker(proc)


def run_if_enabled(version: str = "") -> int | None:
    """Return None when this process should serve MCP directly, else the exit code."""
    from web_search_neo import auto_update

    if os.environ.get(auto_update.WORKER_ENV, "").strip():
        return None
    if not _truthy(SUPERVISOR_ENV, "1"):
        return None
    if not auto_update.auto_update_enabled() or auto_update.checkout_root() is None:
        return None
    _log(f"starting supervisor for Web Search Neo {version}".rstrip())
    return McpSupervisor(version).run()
