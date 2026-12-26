"""Durable profile recovery and destructive-boundary checks use only task-owned fakes."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from web_search_neo import browser_tools, owned_parking, persist_actions
from web_search_neo.sessions import owned_profiles

_REAL_CREATE_DRIVER = browser_tools.create_driver
_REAL_OWNER_ALIVE = owned_parking.owner_alive


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_SEARCH_NEO_PROFILE_ROOT", str(tmp_path / "profiles"))
    monkeypatch.setenv("WEB_SEARCH_NEO_PARKED_SESSIONS_FILE", str(tmp_path / "registry.json"))
    state = SimpleNamespace(created=[], live={}, fail=False)
    monkeypatch.setattr(browser_tools, "_sessions", {})
    monkeypatch.setattr(browser_tools, "effective_max_sessions", lambda: (30, "fixture"))
    monkeypatch.setattr(browser_tools, "_reset_session_runtime_state", lambda session: None)
    monkeypatch.setattr(persist_actions, "_ensure_watchdog", lambda *args: None)
    monkeypatch.setattr(persist_actions.process_probe, "detached_launch", nullcontext)
    monkeypatch.setattr(persist_actions.page_guards, "setup_owned", lambda *args: None)
    monkeypatch.setattr(owned_parking, "outlives_client", lambda: None)
    monkeypatch.setattr(owned_parking, "let_go", lambda driver: None)
    monkeypatch.setattr(owned_parking, "owner_alive", lambda rec: rec.get("owner_pid") == os.getpid())
    monkeypatch.setattr(owned_parking, "driver_answers", lambda rec: rec.get("webdriver_session_id") in state.live)
    monkeypatch.setattr(owned_parking, "driver_alive", lambda rec: rec.get("webdriver_session_id") in state.live)
    monkeypatch.setattr(owned_parking, "chrome_alive", lambda rec: False)
    monkeypatch.setattr(owned_parking.process_probe, "process_alive", lambda pid: False)

    class Driver:
        def __init__(self, profile):
            self.profile = profile
            self.session_id = f"fake-{len(state.created)}"
            self.window_handles = ["same-window"]
            self.current_window_handle = "same-window"
            self.switch_to = SimpleNamespace(window=lambda handle: None)
            state.live[self.session_id] = self

        def get(self, url):
            self.url = url

        def quit(self):
            state.live.pop(self.session_id, None)

    def create(**options):
        record = options["owned_profile"]
        path = owned_profiles.validate(record, for_launch=True)
        if state.fail:
            raise RuntimeError("planted launch failure")
        state.created.append(path)
        return Driver(path)

    def open_page(url, session_id="default", **options):
        driver = create(**options)
        driver.get(url)
        record = options["owned_profile"]
        browser_tools._sessions[session_id] = browser_tools.BrowserSession(
            driver=driver, headless=options.get("headless") is not False, profile_mode=options["profile_mode"],
            last_url=url, last_title="Saved work", owned_profile=record, owned_record_token=record["token"])
        return {"session_id": session_id}

    monkeypatch.setattr(browser_tools, "create_driver", create)
    monkeypatch.setattr(browser_tools, "open_page", open_page)
    monkeypatch.setattr(browser_tools, "_page_summary", lambda driver, name: {"session_id": name})
    monkeypatch.setattr(owned_parking, "ResumedChrome", lambda rec: state.live[rec["webdriver_session_id"]])
    monkeypatch.setattr(owned_parking, "describe_driver", lambda driver: {
        "webdriver_session_id": driver.session_id, "profile_dir": driver.profile,
        "window_handle": "same-window", "driver_pid": 99999991, "driver_started": "fixture-driver",
        "chrome_pid": 99999992, "chrome_started": "fixture-chrome"})
    yield state
    browser_tools._sessions.clear()


def parked_profile(runtime, name="work"):
    persist_actions.open_page("https://example.test/work", session_id=name, profile_mode="isolated", headless=False)
    profile = Path(owned_parking.read(name)["profile_dir"])
    sentinel = profile / "Default" / "IndexedDB" / "application.leveldb"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_bytes(b"pending-operation-original-bytes")
    persist_actions._park_at_exit()
    runtime.live.clear()  # simulated Windows job/client death; no real process exists
    return owned_parking.read(name), sentinel


def test_dead_browser_relaunches_the_same_profile_and_keeps_local_storage(runtime):
    record, sentinel = parked_profile(runtime)
    original = sentinel.read_bytes()
    answer = persist_actions.reattach("work")
    restored = browser_tools._sessions["work"]
    assert answer["reattached"] is True and restored.pending_notice["browser_relaunched"] is True
    assert runtime.created == [record["profile_dir"], record["profile_dir"]]
    assert restored.headless is False and restored.profile_mode == "isolated"
    assert restored.last_title == "Saved work" and sentinel.read_bytes() == original
    assert owned_parking.read("work").get("launch_pending") is None


def test_fresh_dead_profile_is_not_reaped_or_deleted(runtime):
    record, sentinel = parked_profile(runtime)
    assert owned_parking.reap_expired() == []
    assert owned_parking.read("work")["token"] == record["token"]
    assert sentinel.read_bytes() == b"pending-operation-original-bytes"


@pytest.mark.parametrize("phase", ["live", "launching", "parked"])
def test_watchdog_keeps_fresh_storage_when_the_owner_and_browser_are_gone(runtime, monkeypatch, phase):
    record, sentinel = parked_profile(runtime)
    owned_parking.claim("work", lambda current: {"state": phase, "owner_pid": os.getpid() + 1})
    monkeypatch.setattr(owned_parking, "owner_alive", lambda current: False)
    delay = owned_parking._watch_once("work", record["token"], 1)
    assert delay is not None and delay >= 0
    assert owned_parking.read("work")["state"] == "parked" and sentinel.exists()


def test_driver_death_does_not_launch_over_a_still_running_recorded_browser(runtime, monkeypatch):
    record, sentinel = parked_profile(runtime)
    monkeypatch.setattr(owned_parking.process_probe, "process_alive", lambda pid: pid == record["chrome_pid"])
    monkeypatch.setattr(owned_parking.process_probe, "started_at", lambda pid: record["chrome_started"])
    with pytest.raises(persist_actions.ReattachRefused, match="proven stopped"):
        persist_actions.adopt("work", record)
    assert len(runtime.created) == 1 and sentinel.exists()


@pytest.mark.parametrize("action", ["resume", "cleanup"])
def test_an_unreadable_live_process_stamp_is_not_proof_of_browser_death(runtime, monkeypatch, action):
    record, sentinel = parked_profile(runtime)
    monkeypatch.setattr(owned_parking.process_probe, "process_alive", lambda pid: pid == record["chrome_pid"])
    monkeypatch.setattr(owned_parking.process_probe, "started_at", lambda pid: None)
    if action == "resume":
        with pytest.raises(persist_actions.ReattachRefused, match="not proven stopped"):
            persist_actions.adopt("work", record)
    else:
        refused = owned_parking.retire_and_forget("work", force=True)
        assert refused["profile_removed"] is False
    assert sentinel.exists() and len(runtime.created) == 1


def test_a_known_reused_pid_does_not_block_recovery_of_the_old_dead_browser(runtime, monkeypatch):
    record, sentinel = parked_profile(runtime)
    monkeypatch.setattr(owned_parking.process_probe, "process_alive", lambda pid: True)
    monkeypatch.setattr(owned_parking.process_probe, "started_at", lambda pid: "known-new-process")
    response = persist_actions.reattach("work")
    assert response["reattached"] is True and len(runtime.created) == 2 and sentinel.exists()


def test_a_foreign_owner_with_an_unreadable_start_stamp_cannot_be_taken_over(runtime, monkeypatch):
    record, sentinel = parked_profile(runtime)
    foreign = owned_parking.claim("work", lambda current: {
        "state": "live", "owner_pid": os.getpid() + 100, "owner_started": "known-old-owner"})
    monkeypatch.setattr(owned_parking, "owner_alive", _REAL_OWNER_ALIVE)
    monkeypatch.setattr(owned_parking.process_probe, "process_alive", lambda pid: True)
    monkeypatch.setattr(owned_parking.process_probe, "started_at", lambda pid: None)
    with pytest.raises(persist_actions.ReattachRefused, match="live in another MCP"):
        persist_actions.adopt("work", foreign)
    assert owned_parking.read("work") == foreign and sentinel.exists() and len(runtime.created) == 1


def test_expired_dead_profile_is_cleaned_only_inside_the_task_owned_root(runtime):
    record, sentinel = parked_profile(runtime)
    owned_parking.claim("work", lambda current: {"updated_at": time.time() - 1000000})
    [closed] = owned_parking.reap_expired()
    assert closed["profile_removed"] is True
    assert not sentinel.parent.exists() and owned_parking.read("work") is None
    assert Path(record["profile_dir"]).is_relative_to(owned_profiles.profile_root())


def test_cleanup_keeps_storage_when_a_published_process_cannot_be_proven_dead(runtime):
    record, sentinel = parked_profile(runtime)
    owned_parking.claim("work", lambda current: {"chrome_pid": None})
    refused = owned_parking.retire_and_forget("work", force=True)
    assert refused["profile_removed"] is False and "verified" in refused["problem"]
    assert sentinel.exists() and owned_parking.read(record["session_id"]) is not None


def test_a_stale_retirement_token_cannot_remove_a_new_owners_profile(runtime):
    record, sentinel = parked_profile(runtime)
    owned_parking.claim("work", lambda current: {"state": "retiring", "token": "new-retirement-owner"})
    with pytest.raises(ValueError, match="identity changed"):
        owned_profiles.remove(record, lambda current: True)
    assert sentinel.read_bytes() == b"pending-operation-original-bytes"


@pytest.mark.parametrize("damage", ["wrong", "oversize", "directory", "missing"])
@pytest.mark.parametrize("action", ["recovery", "cleanup"])
def test_invalid_marker_refuses_recovery_and_cleanup_without_losing_data(runtime, damage, action):
    record, sentinel = parked_profile(runtime)
    marker = Path(record["profile_dir"]) / owned_profiles.MARKER_NAME
    marker.unlink()
    if damage == "wrong":
        marker.write_text(json.dumps({"v": 1, "session": "another", "marker_id": record["marker_id"]}))
    elif damage == "oversize":
        marker.write_bytes(b"x" * (owned_profiles.MARKER_BYTES + 1))
    elif damage == "directory":
        marker.mkdir()
    if action == "recovery":
        with pytest.raises(persist_actions.ReattachRefused, match="retained"):
            persist_actions.adopt("work", record)
    else:
        refused = owned_parking.retire_and_forget("work", force=True)
        assert refused["profile_removed"] is False and refused["problem"]
    assert sentinel.read_bytes() == b"pending-operation-original-bytes"
    assert len(runtime.created) == 1


def test_outside_profile_path_is_not_launched_or_deleted(runtime, tmp_path):
    record, sentinel = parked_profile(runtime)
    outside = tmp_path / "outside"
    outside.mkdir()
    other = outside / "foreign-data"
    other.write_bytes(b"foreign")
    bad = owned_parking.write("work", {**record, "profile_dir": str(outside)}, expected_token=record["token"])
    refused = owned_parking.retire_and_forget("work", force=True)
    assert refused["profile_removed"] is False
    assert other.read_bytes() == b"foreign" and sentinel.exists()
    with pytest.raises(ValueError, match="escaped"):
        owned_profiles.validate(owned_parking.read(bad["session_id"]))


def test_user_chrome_data_root_is_never_created_as_an_owned_profile(runtime, monkeypatch, tmp_path):
    forbidden = tmp_path / "Google" / "Chrome" / "User Data"
    monkeypatch.setenv("WEB_SEARCH_NEO_PROFILE_ROOT", str(forbidden))
    with pytest.raises(ValueError, match="browser data"):
        persist_actions.open_page("https://example.test/work", session_id="unsafe", profile_mode="isolated")
    assert not forbidden.exists() and runtime.created == []


def test_an_unmarked_existing_profile_is_not_silently_claimed(runtime):
    path = owned_profiles.path_for("unmarked")
    path.mkdir(parents=True)
    sentinel = path / "foreign-data"
    sentinel.write_bytes(b"unclaimed")
    with pytest.raises(ValueError, match="unmarked existing"):
        persist_actions.open_page("https://example.test/work", session_id="unmarked", profile_mode="isolated")
    assert sentinel.read_bytes() == b"unclaimed" and runtime.created == []
    assert not (path / owned_profiles.MARKER_NAME).exists()


def test_junction_escape_is_refused_without_touching_its_target(runtime, tmp_path):
    record = owned_parking.reserve("junction", "isolated", True, None)
    destination = tmp_path / "outside"
    destination.mkdir()
    sentinel = destination / "foreign-data"
    sentinel.write_bytes(b"foreign")
    path = Path(record["profile_dir"])
    path.parent.mkdir(parents=True)
    assert path.is_relative_to(tmp_path) and destination.is_relative_to(tmp_path)
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(destination)],
                       capture_output=True, check=True)
    else:
        path.symlink_to(destination, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink or junction"):
        owned_profiles.prepare(record)
    assert sentinel.read_bytes() == b"foreign"


def test_launch_failure_retains_a_parked_profile_for_retry(runtime):
    record, sentinel = parked_profile(runtime)
    runtime.fail = True
    with pytest.raises(persist_actions.ReattachRefused, match="retained"):
        persist_actions.adopt("work", record)
    current = owned_parking.read("work")
    assert current["state"] == "parked" and current["owner_pid"] is None
    assert current["profile_dir"] == record["profile_dir"] and sentinel.exists()
    assert current["launch_pending"]


@pytest.mark.parametrize("action", ["resume", "cleanup", "ttl-cleanup", "discovery"])
def test_an_interrupted_relaunch_cannot_reuse_old_dead_pid_proof(runtime, monkeypatch, action):
    record, sentinel = parked_profile(runtime)
    runtime.fail = True
    with pytest.raises(persist_actions.ReattachRefused):
        persist_actions.adopt("work", record)
    unknown = owned_parking.read("work")
    assert unknown["webdriver_session_id"] == record["webdriver_session_id"]
    runtime.fail = False
    if action == "resume":
        with pytest.raises(persist_actions.ReattachRefused, match="not proven stopped"):
            persist_actions.adopt("work", unknown)
    elif action in {"cleanup", "ttl-cleanup"}:
        if action == "ttl-cleanup":
            owned_parking.claim("work", lambda current: {"updated_at": time.time() - 1000000})
            [refused] = owned_parking.reap_expired()
        else:
            refused = owned_parking.retire_and_forget("work", force=True)
        assert refused["profile_removed"] is False
    else:
        monkeypatch.setattr(browser_tools, "sessions_overview", lambda: {"sessions": []})
        [row] = persist_actions.sessions_overview()["session_directory"]
        assert row["recoverable"] is False and "resume_action" not in row
    assert sentinel.read_bytes() == b"pending-operation-original-bytes" and len(runtime.created) == 1


def test_two_recovery_owners_launch_only_one_driver(runtime, monkeypatch):
    record, sentinel = parked_profile(runtime)
    entered, release = threading.Event(), threading.Event()
    create = browser_tools.create_driver

    def delayed(**options):
        entered.set()
        assert release.wait(5)
        return create(**options)

    monkeypatch.setattr(browser_tools, "create_driver", delayed)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(persist_actions.adopt, "work", record)
        assert entered.wait(5)
        second = pool.submit(persist_actions.adopt, "work", record)
        try:
            with pytest.raises(ValueError, match="another owner|changed"):
                second.result(timeout=5)
        finally:
            release.set()
        first.result(timeout=5)
    assert len(runtime.created) == 2 and sentinel.exists()


@pytest.mark.parametrize("action", ["park", "record_live", "finish", "write", "forget"])
def test_stale_session_cannot_overwrite_or_forget_a_new_owner(runtime, action):
    persist_actions.open_page("https://example.test/work", session_id="work", profile_mode="isolated")
    session = browser_tools._sessions["work"]
    old = owned_parking.read("work")
    newer = owned_parking.claim("work", lambda current: {"token": "new-owner-token"})
    if action in {"park", "record_live"}:
        with pytest.raises(ValueError, match="Stale"):
            getattr(persist_actions, action)("work", session)
    elif action == "write":
        with pytest.raises(ValueError, match="stale"):
            owned_parking.write("work", old, expected_token=old["token"])
    elif action == "forget":
        assert owned_parking.forget("work", old["token"]) is False
    else:
        persist_actions._finish("work", old)
    assert owned_parking.read("work") == newer
    assert Path(newer["profile_dir"]).is_dir()


def test_explicit_close_cannot_delete_a_profile_while_a_constructor_owns_it(runtime):
    record = owned_parking.reserve("launching", "isolated", True, None)
    owned_profiles.prepare(record)
    assert owned_parking.retire_and_forget("launching", force=True) is None
    assert owned_parking.read("launching")["token"] == record["token"]
    assert Path(record["profile_dir"]).is_dir()


def test_published_live_token_cannot_start_a_second_browser_on_the_same_profile(runtime):
    persist_actions.open_page("https://example.test/work", session_id="work", profile_mode="isolated")
    with pytest.raises(ValueError, match="launching owner"):
        owned_profiles.validate(owned_parking.read("work"), for_launch=True)
    assert len(runtime.created) == 1


def test_unpublished_session_names_are_bounded_before_any_profile_creation(runtime):
    for number in range(owned_profiles.MAX_PROFILES):
        owned_parking.reserve(f"reserved-{number}", "isolated", True, None)
    with pytest.raises(ValueError, match="limit reached"):
        owned_parking.reserve("overflow", "isolated", True, None)
    assert not owned_profiles.profile_root().exists()


@pytest.mark.parametrize("action", ["cleanup", "resume"])
def test_unknown_interrupted_constructor_retains_storage_without_a_blind_relaunch(runtime, action):
    record = owned_parking.reserve("unknown", "isolated", False, None)
    owned_profiles.prepare(record)
    owned_profiles.validate(record, for_launch=True)
    parked = owned_parking.claim("unknown", lambda current: {"state": "parked", "owner_pid": None})
    if action == "cleanup":
        refused = owned_parking.retire_and_forget("unknown", force=True)
        assert refused["profile_removed"] is False and refused["problem"]
    else:
        with pytest.raises(persist_actions.ReattachRefused, match="not proven stopped"):
            persist_actions.adopt("unknown", parked)
    assert Path(record["profile_dir"]).is_dir() and runtime.created == []


def test_owned_driver_is_published_before_page_setup_and_uses_the_exact_profile(runtime, monkeypatch):
    record = owned_parking.reserve("early", "isolated", False, None)
    owned_profiles.prepare(record)
    captured = []

    def page_timeout(seconds):
        captured.append(owned_parking.read("early")["webdriver_session_id"])

    driver = SimpleNamespace(profile=record["profile_dir"], session_id="constructed",
        set_page_load_timeout=page_timeout, set_script_timeout=lambda seconds: None)

    def construct(**options):
        captured.append(options["options"].arguments)
        return driver

    monkeypatch.setattr(browser_tools, "_latest_cached_chromedriver", lambda: None)
    monkeypatch.setattr(browser_tools, "Service", lambda **options: SimpleNamespace())
    monkeypatch.setattr(browser_tools.webdriver, "Chrome", construct)
    _REAL_CREATE_DRIVER(headless=False, profile_mode="isolated", owned_profile=record)
    assert captured[1] == "constructed"
    assert [arg for arg in captured[0] if arg.startswith("--user-data-dir=")] == [f"--user-data-dir={record['profile_dir']}"]


@pytest.mark.parametrize("owned", [True, False])
def test_cached_driver_fallback_never_retries_an_unknown_owned_constructor(runtime, monkeypatch, owned):
    record = owned_parking.reserve("constructor", "isolated", False, None) if owned else None
    if record:
        owned_profiles.prepare(record)
    calls = []
    driver = SimpleNamespace(profile=record["profile_dir"] if record else "unused", session_id="fallback",
        set_page_load_timeout=lambda seconds: None, set_script_timeout=lambda seconds: None)

    def construct(**options):
        calls.append(options)
        if len(calls) == 1:
            raise RuntimeError("constructor may have started a browser")
        return driver

    monkeypatch.setattr(browser_tools, "_latest_cached_chromedriver", lambda: Path("fixture-driver"))
    monkeypatch.setattr(browser_tools, "Service", lambda **options: SimpleNamespace())
    monkeypatch.setattr(browser_tools.webdriver, "Chrome", construct)
    if owned:
        with pytest.raises(Exception, match="constructor may have started"):
            _REAL_CREATE_DRIVER(headless=False, profile_mode="isolated", owned_profile=record)
        assert len(calls) == 1 and Path(record["profile_dir"]).exists()
    else:
        assert _REAL_CREATE_DRIVER(headless=False, profile_mode="isolated") is driver
        assert len(calls) == 2


def test_discovery_reports_an_unknown_constructor_without_promising_a_safe_resume(runtime, monkeypatch):
    record = owned_parking.reserve("unknown", "isolated", False, None)
    owned_profiles.prepare(record)
    owned_profiles.validate(record, for_launch=True)
    owned_parking.claim("unknown", lambda current: {"state": "parked", "owner_pid": None})
    monkeypatch.setattr(browser_tools, "sessions_overview", lambda: {"sessions": []})
    [row] = persist_actions.sessions_overview()["session_directory"]
    assert row["recoverable"] is False and row["recovery_note"]
    assert "resume_action" not in row and Path(record["profile_dir"]).is_dir()
@pytest.mark.parametrize("probe, removed", [(False, True), (True, False), (None, False)])
def test_legacy_record_without_chrome_pid_is_checked_against_the_profile(runtime, monkeypatch, probe, removed):
    record, sentinel = parked_profile(runtime)
    owned_parking.claim("work", lambda current: {"chrome_pid": None, "chrome_started": None})
    calls = []
    monkeypatch.setattr(owned_parking.process_probe, "profile_in_use",
                        lambda path: calls.append(str(path)) or probe)
    answer = owned_parking.retire_and_forget("work", force=True)
    assert calls and set(calls) == {record["profile_dir"]}
    if removed:
        assert answer["browser_stopped"] is True and answer["profile_removed"] is True
        assert not sentinel.exists() and owned_parking.read("work") is None
    else:
        assert answer["profile_removed"] is False and "verified" in answer["problem"]
        assert sentinel.exists() and owned_parking.read("work") is not None


def test_failed_profile_removal_keeps_the_marker_and_a_retry_finishes(runtime, monkeypatch):
    record, sentinel = parked_profile(runtime)
    real_rmtree = owned_profiles.shutil.rmtree

    def locked(path, *args, **kwargs):
        raise PermissionError(f"still in use: {path}")

    monkeypatch.setattr(owned_profiles.shutil, "rmtree", locked)
    answer = owned_parking.retire_and_forget("work", force=True)
    profile = Path(record["profile_dir"])
    assert answer["profile_removed"] is False and "still in use" in answer["problem"]
    assert profile.exists() and (profile / owned_profiles.MARKER_NAME).exists()
    current = owned_parking.read("work")
    assert current["state"] == "retiring" and current["profile_retirement_verified"] is True
    monkeypatch.setattr(owned_profiles.shutil, "rmtree", real_rmtree)
    owned_parking.claim("work", lambda row: {"retiring_at": time.time() - 1000})
    retry = owned_parking.retire_and_forget("work", force=True)
    assert retry["browser_stopped"] is True and retry["profile_removed"] is True
    assert not profile.exists() and owned_parking.read("work") is None


def test_verified_retirement_finishes_even_when_the_marker_disappeared(runtime):
    record, sentinel = parked_profile(runtime)
    owned_parking.claim("work", lambda row: {
        "state": "retiring", "retiring_at": time.time() - 1000, "profile_retirement_verified": True})
    marker = Path(record["profile_dir"]) / owned_profiles.MARKER_NAME
    marker.unlink()
    answer = owned_parking.retire_and_forget("work", force=True)
    assert answer["browser_stopped"] is True and answer["profile_removed"] is True
    assert not sentinel.exists() and owned_parking.read("work") is None
