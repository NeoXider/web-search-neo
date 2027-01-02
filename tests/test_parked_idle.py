"""Clock, driver, process and kernel doubles only. Never inspect a personal profile."""
from contextlib import nullcontext
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from web_search_neo import browser_tools as b, owned_parking as p, persist_actions as pa
from web_search_neo.sessions import owned_profiles


@pytest.fixture
def parked(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_SEARCH_NEO_PARKED_SESSIONS_FILE", str(tmp_path / "test.json"))
    monkeypatch.setenv("WEB_SEARCH_NEO_PROFILE_ROOT", str(tmp_path / "profiles"))
    monkeypatch.setenv("WEB_SEARCH_NEO_SESSION_IDLE_TTL", "120")
    monkeypatch.setenv("WEB_SEARCH_NEO_PARKED_SESSION_TTL", "3600")
    clock = SimpleNamespace(now=1000, owner=True, running=True, stops=0)
    monkeypatch.setattr(p.time, "time", lambda: clock.now)
    monkeypatch.setattr(p.process_probe, "detached_launch", nullcontext)
    monkeypatch.setattr(p.process_probe, "started_at", lambda pid: "proof")
    monkeypatch.setattr(p.process_probe, "process_alive", lambda pid: clock.running)
    monkeypatch.setattr(p.process_tree, "chrome_child", lambda *args: (21, "proof"))
    monkeypatch.setattr(p.process_probe, "children", lambda *args: [(21, "chrome")])
    monkeypatch.setattr(p, "owner_alive", lambda row: clock.owner and bool(row.get("owner_pid")))
    monkeypatch.setattr(p, "let_go", lambda driver: None)
    monkeypatch.setattr(p, "outlives_client", lambda: None)
    monkeypatch.setattr(p, "ensure_watchdog", lambda *args: None)
    monkeypatch.setattr(b, "_sessions", {})
    monkeypatch.setattr(b, "_reset_session_runtime_state", lambda session: None)
    monkeypatch.setattr(p, "driver_answers", lambda row: clock.running)
    monkeypatch.setattr(p, "describe_driver", lambda driver: dict(
        chrome_pid=21, driver_pid=20, chrome_started="proof", driver_started="proof",
        executor_url="http://localhost:55123", webdriver_session_id="fixture"))

    def open_driver(url, session_id, **kwargs):
        if session_id not in b._sessions:
            b._sessions[session_id] = b.BrowserSession(
                driver=object(), profile_mode=kwargs["profile_mode"], headless=kwargs["headless"])
        return {}

    def quit_driver():
        clock.stops += 1
        clock.running = False

    monkeypatch.setattr(b, "open_page", open_driver)
    monkeypatch.setattr(p, "ResumedChrome", lambda row: SimpleNamespace(quit=quit_driver))
    monkeypatch.setattr(p._scripts, "kill_process_tree", lambda *a, **k: pytest.fail("unexpected process kill"))

    def open_session(persist=None, headless=True, mode="isolated", crash=False, promote=False, live=False):
        opts = dict(session_id="test", profile_mode=mode, headless=headless)
        pa.open_page("about:blank", **opts, persist=persist)
        if promote:
            pa.open_page("about:blank", **opts, persist=True)
        if crash:
            clock.owner = False
            b._sessions.clear()
            clock.now += 70
            p._watch_once("test", p.read("test")["token"], 5)
        elif not live:
            assert pa._park_at_exit() == ["test"]
        row = p.read("test")
        clock.token = row["token"]
        clock.marker = Path(row["profile_dir"]) / owned_profiles.MARKER_NAME
        assert clock.marker.is_file()
        return clock

    yield open_session
    b._sessions.clear()


@pytest.mark.parametrize("periodic", [False, True])
@pytest.mark.parametrize("resume", ["open", "reattach"])
@pytest.mark.parametrize("persist", [None, True])
def test_live_idle_retains_profile_and_resumes_in_same_server(parked, monkeypatch, periodic, resume, persist):
    from web_search_neo import macro_jobs

    clock = parked(live=True, persist=persist)
    monkeypatch.setattr(macro_jobs, "active_sessions", lambda: set())
    monkeypatch.setattr(b, "_close_one", lambda *args: None)
    monkeypatch.setattr(b, "effective_max_sessions", lambda: (1, "test"))
    monkeypatch.setattr(b, "_page_summary", lambda *args: {})
    monkeypatch.setattr(b._idle, "start", lambda *args: None)
    monkeypatch.setattr(pa.page_guards, "setup_owned", lambda *args: None)
    monkeypatch.setattr(pa.quiet_unload, "setup", lambda *a, **k: None)
    b._sessions["test"].last_used -= 121
    clock.now += 121
    assert b._drop_idle_sessions(periodic=periodic) == ["test"]
    assert clock.marker.exists() and p.read("test")["state"] == "parked"
    assert "test" not in b._pending_sessions and "test" not in b._sessions
    assert clock.running is bool(persist)
    assert p.read("test")["updated_at"] == clock.now

    driver = SimpleNamespace(window_handles=["main"], switch_to=SimpleNamespace(window=lambda _: None))
    def relaunch(**options):
        assert Path(options["owned_profile"]["profile_dir"]) == clock.marker.parent
        assert not clock.running
        clock.running = True
        return driver

    monkeypatch.setattr(b, "create_driver", relaunch)
    monkeypatch.setattr(p, "ResumedChrome", lambda row: driver)
    if resume == "open":
        pa.open_page("about:blank", session_id="test", profile_mode="isolated", headless=True)
    else:
        assert pa.reattach("test")["reattached"] is True
    assert b._sessions["test"].driver is driver and clock.running
    assert p.read("test")["state"] == "live" and clock.marker.exists()
    assert b._sessions["test"].pending_notice["browser_relaunched"] is (persist is None)


@pytest.mark.parametrize("legacy", [False, True])
def test_mcp_open_arms_both_watchers_before_navigation(parked, monkeypatch, legacy):
    from web_search_neo import main

    events = []
    monkeypatch.setattr(p, "ensure_watchdog", lambda *args: events.append("owned"))
    monkeypatch.setattr(b._idle, "start", lambda ttl: events.append(("idle", ttl)))
    monkeypatch.setattr(b, "effective_max_sessions", lambda: (30, "test"))
    monkeypatch.setattr(b, "create_driver", lambda *args, **kw: object())

    def navigate(url, session_id, **kwargs):
        b._create_session(session_id, 800, 600, kwargs["headless"], profile_mode=kwargs["profile_mode"],
                          owned_profile=kwargs.get("owned_profile"))
        events.append("navigate")
        return {"session_id": session_id}

    monkeypatch.setattr(b, "open_page", navigate)
    args = dict(session_id="test", url="https://example.test/", profile_mode="isolated", headless=True)
    if legacy:
        asyncio.run(main.legacy_mcp.call_tool("browser_open_page", args))
    else:
        asyncio.run(main.mcp.call_tool("web_action", {"actions": [dict(action="open", **args)]}))
    assert events == ["owned", ("idle", 120), "navigate", "owned"]
    assert p.read("test")["browser_idle_ttl"] == 120


@pytest.mark.parametrize("bad", [{"token":"changed"}, {"launch_pending":"unknown"}, {"owner_pid":44},
                                  {"marker_id":"wrong"}])
def test_idle_does_not_close_or_drop_unproven_live_owner(parked, monkeypatch, bad):
    from web_search_neo import macro_jobs

    clock = parked(live=True)
    monkeypatch.setattr(macro_jobs, "active_sessions", lambda: set())
    monkeypatch.setattr(b, "_close_one", lambda *args: pytest.fail("explicit close"))
    b._sessions["test"].last_used -= 121
    p.claim("test", lambda row: bad)
    before = p.read("test")
    assert not b._drop_idle_sessions(periodic=True)
    assert "test" in b._sessions and "test" not in b._pending_sessions
    assert p.read("test") == before and clock.marker.exists() and clock.running


@pytest.mark.parametrize("crash", [False, True])
@pytest.mark.parametrize("mode", ["temporary", "isolated"])
def test_default_headless_releases_process_but_keeps_profile(parked, crash, mode):
    clock = parked(crash=crash, mode=mode)
    stamp = p.read("test")["updated_at"]
    clock.now += 119
    p._watch_once("test", clock.token, 5)
    assert clock.running
    clock.now += 1
    p._watch_once("test", clock.token, 5)
    assert not clock.running and clock.stops == 1
    row = p.read("test")
    assert row["state"] == "parked" and row["updated_at"] == stamp and clock.marker.exists()
    assert p.profile_processes_stopped(row)
    assert row["executor_url"] is None
    p._watch_once("test", row["token"], 5)
    assert clock.stops == 1
    clock.now = stamp + 3601
    p._watch_once("test", row["token"], 5)
    assert p.read("test") is None and not clock.marker.exists()


@pytest.mark.parametrize("options", [dict(persist=True), dict(headless=False), dict(promote=True)])
def test_no_early_shutdown_for_explicit_or_visible(parked, options):
    clock = parked(**options)
    clock.now += 300
    p._watch_once("test", clock.token, 5)
    assert clock.running and clock.marker.exists()


def test_legacy_operator_exact_opt_in_keeps_storage(parked, capsys):
    clock = parked(persist=True)
    clock.now += 360
    assert p.main(["--list-suspendable"]) == 0
    text = capsys.readouterr().out
    assert "driver 20 chrome 21" in text and clock.token not in text and "test" not in text
    assert p.main(["--suspend-parked", "wrong"]) == 1 and clock.running
    assert p.main(["--suspend-parked", text.split()[0]]) == 0 and not clock.running
    assert clock.marker.exists() and p.read("test")["state"] == "parked"
    assert p.main(["--suspend-parked", text.split()[0]]) == 1


def test_stale_selection_cannot_close_a_new_owner(parked, capsys):
    clock = parked(persist=True)
    clock.now += 360
    p.main(["--list-suspendable"])
    seal = capsys.readouterr().out.split()[0]
    p.claim("test", lambda row: dict(token="different", state="live", owner_pid=111))
    assert p.main(["--suspend-parked", seal]) == 1
    assert clock.running and clock.marker.exists()


def test_disabled_and_legacy_do_not_shorten_retention(parked, monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_NEO_SESSION_IDLE_TTL", "0")
    clock = parked()
    monkeypatch.setenv("WEB_SEARCH_NEO_SESSION_IDLE_TTL", "30")
    clock.now += 600
    p._watch_once("test", clock.token, 5)
    assert clock.running and clock.marker.exists()


@pytest.mark.parametrize("change", [
    {"state":"live","owner_pid":44}, {"state":"launching","owner_pid":44},
    {"token":"replacement"}, {"profile_mode":"current"}, {"profile_mode":"attach"},
    {"profile_mode":"persistent"}, {"headless":False}, {"launch_pending":"unknown"},
    {"driver_started":"reused"}, {"chrome_started":None}, {"executor_url":"https://example.test/"},
    {"marker_id":"mismatch"}, {"durable_profile":False},
])
def test_changed_or_unverified_ownership_is_untouched(parked, change):
    clock = parked()
    clock.now += 125
    p.claim("test", lambda row: change)
    p._watch_once("test", clock.token, 5)
    assert clock.running and clock.marker.exists()


def test_wrong_driver_parent_cannot_suspend(parked, monkeypatch, capsys):
    clock = parked()
    clock.now += 130
    monkeypatch.setattr(p.process_tree, "chrome_child", lambda *args: (22, "proof"))
    monkeypatch.setattr(p.process_probe, "children", lambda *args: [(22, "chrome")])
    assert p.main(["--list-suspendable"]) == 0
    assert capsys.readouterr().out == ""
    p._watch_once("test", clock.token, 5)
    assert clock.running and clock.marker.exists()


def test_recovery_relaunches_marked_profile_without_a_new_name(parked):
    clock = parked()
    clock.now += 130
    p._watch_once("test", clock.token, 5)
    row = p.read("test")
    assert not clock.running
    driver, relaunched = p.owned_recovery.driver(row, p.driver_answers, p.ResumedChrome,
        lambda **kw: kw["owned_profile"]["profile_dir"], p.profile_processes_stopped)
    assert relaunched and Path(driver) == clock.marker.parent


def test_old_helper_is_replaced_without_changing_legacy_ttl(tmp_path, monkeypatch):
    monkeypatch.setenv("WEB_SEARCH_NEO_PARKED_SESSIONS_FILE", str(tmp_path / "test.json"))
    p.write("older", dict(token="a", state="parked", watchdog_pid=2, watchdog_started="x",
                         watchdog_group="before", watchdog_ttl=7200))
    p.write("newer", dict(token="b", state="launching", browser_idle_ttl=60))
    monkeypatch.setattr(p.process_probe, "same_process", lambda *args: True)
    monkeypatch.setattr(p, "_spawn_watchdog", lambda: dict(watchdog_pid=3, watchdog_started="y",
                                                        watchdog_group="after"))
    p.ensure_watchdog("newer", "b")
    assert p.read("older")["watchdog_ttl"] == 7200
    assert "browser_idle_ttl" not in p.read("older")
    assert {row["watchdog_group"] for row in p.records()} == {"after"}
    assert p.watch_all("before") == 0
