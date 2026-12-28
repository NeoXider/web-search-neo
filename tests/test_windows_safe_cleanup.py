"""Windows ownership tests use invented PIDs, tables and handles on every platform."""
from types import SimpleNamespace

import pytest

from web_search_neo.actions import scripts
from web_search_neo.sessions import process_tree as tree


@pytest.fixture
def stopped(monkeypatch):
    calls = []
    monkeypatch.setattr(scripts, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(scripts.subprocess, "run", lambda *a, **k: pytest.fail("unsafe PID fallback"))
    monkeypatch.setattr(tree, "terminate_verified", lambda pid, stamp: calls.append((pid, stamp)))
    return calls


@pytest.mark.parametrize("snapshot", [None, [], [(1, None)], [(1, "win:99")], [(2, "win:10")]])
def test_missing_or_changed_identity_refuses_the_whole_tree(monkeypatch, stopped, snapshot):
    monkeypatch.setattr(tree, "family", lambda pid: snapshot)
    process = SimpleNamespace(pid=1, stamp="win:10", kill=lambda: pytest.fail("unsafe fallback"))
    assert "cannot verify" in scripts._kill_tree(1, process)
    assert "cannot verify" in scripts.kill_process_tree(1)
    assert not stopped


def test_unverified_branch_and_new_pid_are_skipped_while_proven_siblings_stop(monkeypatch, stopped):
    table = {1: (0, "driver"), 2: (1, "unknown"), 3: (2, "chrome.exe"),
             4: (1, "owned"), 5: (1, "reused"), 6: (1, "older")}
    stamps = {1: "win:10", 2: None, 3: "win:30", 4: "win:20", 5: "win:51", 6: "win:1"}
    monkeypatch.setattr(tree, "windows_table", lambda: table)
    monkeypatch.setattr(tree, "started_at", stamps.get)
    monkeypatch.setattr(tree, "_snapshot_cutoff", lambda: 50)
    problem = scripts.kill_process_tree(1, expected_stamp="win:10")
    assert "unverified subtree at PID 2" in problem and "unverified subtree at PID 5" in problem
    assert stopped == [(4, "win:20"), (1, "win:10")]


def test_parked_browser_never_adopts_an_unproven_chrome(monkeypatch):
    table = {1: (0, "driver"), 2: (1, "chrome.exe"), 3: (1, "chrome.exe"), 4: (1, "chrome.exe")}
    stamps = {1: "win:10", 2: None, 3: "win:1", 4: "win:20"}
    monkeypatch.setattr(tree, "windows_table", lambda: table)
    monkeypatch.setattr(tree, "started_at", stamps.get)
    assert tree.chrome_child(1, "win:10") == (4, "win:20")
    assert tree.chrome_child(1, "win:9") == (None, None)
    assert tree.chrome_child(1, None) == (None, None)


@pytest.mark.parametrize("actual", [None, "win:11", "win:10"])
def test_verify_and_terminate_use_the_same_handle(monkeypatch, actual):
    handle = 123456789
    events = []
    kernel = SimpleNamespace(
        OpenProcess=lambda access, inherit, pid: handle,
        TerminateProcess=lambda h, code: events.append(("terminate", h)) or 1,
        WaitForSingleObject=lambda h, timeout: 0 if timeout else 258,
        CloseHandle=lambda h: events.append(("close", h)),
    )
    monkeypatch.setattr(tree, "_windows_api", lambda: kernel)
    monkeypatch.setattr(tree, "_handle_stamp", lambda api, h: events.append(("check", h)) or actual)
    problem = tree.terminate_verified(1, "win:10")
    if actual == "win:10":
        assert problem is None and events == [("check", handle), ("terminate", handle), ("close", handle)]
    else:
        assert "could not be verified" in problem
        assert events == [("check", handle), ("close", handle)]


@pytest.mark.parametrize("service", [None, SimpleNamespace(service_url="http://localhost:4444")])
def test_missing_service_process_cannot_record_a_browser(monkeypatch, service):
    from web_search_neo import owned_parking
    monkeypatch.setattr(owned_parking, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(tree, "windows_table", lambda: pytest.fail("no driver to inspect"))
    fields = owned_parking.describe_driver(SimpleNamespace(service=service, session_id="test"))
    assert fields["driver_pid"] is fields["driver_started"] is None
    assert fields["chrome_pid"] is fields["chrome_started"] is None


def test_recorded_cleanup_keeps_its_original_identity(monkeypatch, stopped):
    from web_search_neo import owned_parking
    monkeypatch.setattr(owned_parking.process_probe, "same_process", lambda pid, stamp: True)
    monkeypatch.setattr(tree, "family", lambda pid: [(pid, "win:11")])
    owned_parking._RecordedProcess(1, "win:10").kill()
    assert not stopped
