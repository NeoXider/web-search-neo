"""Auto-update supervisor and MCP worker hot-swap tests."""

from __future__ import annotations

import json
import queue
import sys
import threading
import time

import pytest

from web_search_neo import auto_update, mcp_compat, mcp_supervisor


FAKE_WORKER = r'''
import json
import os
import sys

for line in sys.stdin:
    try:
        message = json.loads(line)
    except ValueError:
        continue
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        result = {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {"listChanged": True}},
            "serverInfo": {"name": "fake-worker", "version": "1"},
        }
        print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}), flush=True)
    elif method == "tools/list":
        result = {"tools": [{"name": "ping", "description": "", "inputSchema": {"type": "object"}}]}
        print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}), flush=True)
    elif method == "tools/call":
        if message.get("params", {}).get("name") == "die":
            os._exit(75)
        result = {"content": [{"type": "text", "text": "pong"}], "isError": False}
        print(json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}), flush=True)
'''


class ScriptedInput:
    def __init__(self) -> None:
        self._lines: queue.Queue[bytes | None] = queue.Queue()

    def push(self, value: dict | str) -> None:
        raw = value if isinstance(value, str) else json.dumps(value)
        self._lines.put(raw.encode("utf-8") + b"\n")

    def close(self) -> None:
        self._lines.put(None)

    def readline(self, *args, **kwargs) -> bytes:
        item = self._lines.get()
        return b"" if item is None else item


class CollectedOutput:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buffer = bytearray()
        self._changed = threading.Condition(self._lock)

    def write(self, data: bytes) -> int:
        with self._changed:
            self._buffer.extend(data)
            self._changed.notify_all()
        return len(data)

    def flush(self) -> None:
        return None

    def lines(self) -> list[bytes]:
        with self._lock:
            return bytes(self._buffer).splitlines()

    def messages(self) -> list[dict]:
        result = []
        for line in self.lines():
            try:
                result.append(json.loads(line))
            except ValueError:
                continue
        return result

    def wait_for(self, predicate, timeout: float = 8.0) -> list[dict]:
        deadline = time.monotonic() + timeout
        with self._changed:
            while True:
                messages = []
                for raw in bytes(self._buffer).splitlines():
                    try:
                        messages.append(json.loads(raw))
                    except ValueError:
                        pass
                if predicate(messages):
                    return messages
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AssertionError(f"timed out waiting for output: {messages!r}")
                self._changed.wait(remaining)


def initialize_line(request_id: int = 1) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "tests", "version": "1"},
        },
    }


def initialized_notification() -> dict:
    return {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}


def tools_list_line(request_id: int) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "method": "tools/list", "params": {}}


def tool_call_line(request_id: int, name: str) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": {}},
    }


def write_worker(tmp_path) -> str:
    path = tmp_path / "fake_worker.py"
    path.write_text(FAKE_WORKER, encoding="utf-8")
    return str(path)


def start_supervisor(worker_command, tmp_path, stdin, stdout):
    supervisor = mcp_supervisor.McpSupervisor(
        "test",
        worker_command=worker_command,
        cwd=tmp_path,
        env={"PATH": "", "PYTHONPATH": ""},
        stdin=stdin,
        stdout=stdout,
    )
    outcome: list[int] = []
    thread = threading.Thread(target=lambda: outcome.append(supervisor.run()), daemon=True)
    thread.start()
    return supervisor, thread, outcome


def test_truthy_and_parse_helpers(monkeypatch):
    monkeypatch.setenv("WSN_TEST_TRUTHY", "1")
    assert mcp_supervisor._truthy("WSN_TEST_TRUTHY", "0") is True
    monkeypatch.setenv("WSN_TEST_TRUTHY", "off")
    assert mcp_supervisor._truthy("WSN_TEST_TRUTHY", "1") is False
    monkeypatch.delenv("WSN_TEST_TRUTHY")
    assert mcp_supervisor._truthy("WSN_TEST_TRUTHY", "1") is True
    assert mcp_supervisor._parse(b'{"jsonrpc":"2.0","id":1}')["id"] == 1
    assert mcp_supervisor._parse(b"not json") is None


def test_run_if_enabled_is_off_under_pytest(monkeypatch):
    monkeypatch.delenv(mcp_supervisor.SUPERVISOR_ENV, raising=False)
    assert mcp_supervisor.run_if_enabled("1.0") is None
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv(auto_update.WORKER_ENV, "1")
    assert mcp_supervisor.run_if_enabled("1.0") is None
    monkeypatch.delenv(auto_update.WORKER_ENV, raising=False)
    monkeypatch.setenv(mcp_supervisor.SUPERVISOR_ENV, "0")
    assert mcp_supervisor.run_if_enabled("1.0") is None
    monkeypatch.setenv(mcp_supervisor.SUPERVISOR_ENV, "1")
    monkeypatch.setattr(auto_update, "checkout_root", lambda *a, **k: None)
    assert mcp_supervisor.run_if_enabled("1.0") is None


def test_supervisor_proxies_initialize_and_tools_calls(tmp_path):
    worker = write_worker(tmp_path)
    client_in = ScriptedInput()
    client_out = CollectedOutput()
    _, thread, outcome = start_supervisor([sys.executable, worker], tmp_path, client_in, client_out)

    client_in.push(initialize_line())
    client_in.push(initialized_notification())
    client_in.push(tools_list_line(2))
    messages = client_out.wait_for(
        lambda items: any(item.get("id") == 2 for item in items)
    )
    assert any(item.get("id") == 1 and item.get("result", {}).get("serverInfo", {}).get("name") == "fake-worker" for item in messages)
    assert next(item for item in messages if item.get("id") == 2)["result"]["tools"][0]["name"] == "ping"

    client_in.push(tool_call_line(3, "ping"))
    messages = client_out.wait_for(lambda items: any(item.get("id") == 3 for item in items))
    assert next(item for item in messages if item.get("id") == 3)["result"]["content"][0]["text"] == "pong"

    client_in.close()
    thread.join(10.0)
    assert not thread.is_alive()
    assert outcome == [0]


def test_supervisor_replays_initialize_when_worker_exits_75(tmp_path):
    worker = write_worker(tmp_path)
    client_in = ScriptedInput()
    client_out = CollectedOutput()
    _, thread, outcome = start_supervisor([sys.executable, worker], tmp_path, client_in, client_out)

    client_in.push(initialize_line())
    client_in.push(initialized_notification())
    client_in.push(tools_list_line(2))
    client_out.wait_for(lambda items: any(item.get("id") == 2 for item in items))

    client_in.push(tool_call_line(3, "die"))
    messages = client_out.wait_for(
        lambda items: any(item.get("method") == "notifications/tools/list_changed" for item in items)
    )
    assert sum(1 for item in messages if item.get("id") == 1) == 1

    client_in.push(tool_call_line(4, "ping"))
    messages = client_out.wait_for(lambda items: any(item.get("id") == 4 for item in items))
    assert next(item for item in messages if item.get("id") == 4)["result"]["content"][0]["text"] == "pong"
    assert not any(item.get("id") == 3 for item in messages)

    client_in.close()
    thread.join(10.0)
    assert not thread.is_alive()
    assert outcome == [0]


def test_active_tool_calls_counter():
    before = mcp_compat.active_tool_calls()
    mcp_compat._enter_tool_call()
    try:
        assert mcp_compat.active_tool_calls() == before + 1
    finally:
        mcp_compat._leave_tool_call()
    assert mcp_compat.active_tool_calls() == before
