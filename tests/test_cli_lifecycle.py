from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
import socket
import sys
import threading

import pytest

from scripts import mcp_cli


def test_local_runtime_preserves_mcp_results_and_loop():
    from web_search_neo.cli_runtime import LocalClient

    client = LocalClient()
    try:
        assert client.call("web_info", {"topic": "actions"})["content"]
        error = client.call("web_action", {"actions": [{"action": "missing_action"}]})
        assert error["isError"] and error["content"]
        assert client.loop.is_running()
    finally:
        client.close()
    assert not client.thread.is_alive()


def test_send_forwards_client_attach_env_without_overriding_explicit_values(monkeypatch, capsys):
    seen = []
    monkeypatch.setenv("WSN_ATTACH_TIMEOUT", "240")
    monkeypatch.setattr(mcp_cli, "send", lambda port, request, timeout: seen.append(request) or {})
    monkeypatch.setattr(sys, "argv", ["mcp_cli.py", "send", "web_action", '''{"actions":[
        {"action":"open","profile_mode":"current"},
        {"action":"attach_tab","attach_timeout_seconds":90},
        {"action":"launch_chrome"}
    ]}'''])
    assert mcp_cli.main() == 0
    capsys.readouterr()
    assert seen[0]["args"]["actions"] == [
        {"action": "open", "profile_mode": "current", "attach_timeout_seconds": 240},
        {"action": "attach_tab", "attach_timeout_seconds": 90},
        {"action": "launch_chrome"},
    ]


@pytest.mark.parametrize(("flags", "expected"), [
    ([], 1800), (["--idle-timeout", "0"], 0), (["--idle-minutes", "2"], 120),
])
def test_serve_cli_accepts_timeout_in_seconds_and_legacy_minutes(monkeypatch, flags, expected):
    seen = []
    monkeypatch.setattr(mcp_cli, "serve", lambda port, out, seconds, **kw: seen.append(seconds) or 0)
    monkeypatch.setattr(sys, "argv", ["mcp_cli.py", "serve", *flags])
    assert mcp_cli.main() == 0
    assert seen == [expected]


@pytest.mark.parametrize("stale_token", [False, True])
def test_send_explains_how_to_restart_missing_daemon(monkeypatch, tmp_path, stale_token):
    token_file = tmp_path / "token"
    monkeypatch.setattr(mcp_cli, "_token_path", lambda port: token_file)
    if stale_token:
        token_file.write_text("stale", encoding="utf-8")
    def refused(*args, **kwargs):
        raise ConnectionRefusedError
    monkeypatch.setattr(socket, "create_connection", refused)
    with pytest.raises(SystemExit, match=r"No daemon on port 47812.*serve --port 47812 --idle-timeout 0"):
        mcp_cli.send(47812, {})


@pytest.mark.parametrize("idle_timeout", [0, 0.1])
def test_idle_timeout_respects_active_requests_and_zero(monkeypatch, tmp_path, capsys, idle_timeout):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    ready, started, release = (threading.Event() for _ in range(3))
    token_file = tmp_path / "token"

    def write_token(port):
        token_file.write_text("fake-token", encoding="utf-8")
        return "fake-token"

    class FakeStdio:
        def __init__(self):
            ready.set()

        def call(self, tool, args):
            started.set()
            assert release.wait(5)
            return {"content": [{"type": "text", "text": "finished"}]}

        def close(self):
            pass

    monkeypatch.setattr(mcp_cli, "_token_path", lambda port: token_file)
    monkeypatch.setattr(mcp_cli, "_write_token", write_token)
    monkeypatch.setattr(mcp_cli, "StdioClient", FakeStdio)
    monkeypatch.setattr(mcp_cli, "_jobs_running", lambda *args: False)

    with ThreadPoolExecutor(2) as pool:
        daemon = pool.submit(mcp_cli.serve, port, tmp_path, idle_timeout)
        try:
            assert ready.wait(3)
            assert mcp_cli.send(port, {"op": "ping"}, 3)["ready"]
            call = pool.submit(mcp_cli.send, port, {"tool": "web_info"}, 3)
            assert started.wait(3)
            with pytest.raises(FutureTimeout):
                daemon.result(timeout=0.25)
            release.set()
            assert call.result(3)["content"] == [{"type": "text", "text": "finished"}]
            if idle_timeout == 0:
                with pytest.raises(FutureTimeout):
                    daemon.result(timeout=0.25)
                assert mcp_cli.send(port, {"op": "stop"}, 3)["stopped"]
            assert daemon.result(3) == 0
        finally:
            release.set()
            if not daemon.done() and token_file.exists():
                try:
                    mcp_cli.send(port, {"op": "stop"}, 1)
                except (OSError, SystemExit):
                    pass
    assert not token_file.exists()
    assert ("Idle for" if idle_timeout else "idle shutdown disabled") in capsys.readouterr().out
