"""Continuation policy without launching Chrome or touching a user's parked registry."""
from __future__ import annotations

from contextlib import nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from web_search_neo import browser_tools, extra_actions, main, owned_parking, persist_actions
from web_search_neo.mcp_compat import registered_tool
from web_search_neo.sessions import parking, roster


@pytest.fixture
def fake_browser(monkeypatch, tmp_path):
    monkeypatch.setenv("WEB_SEARCH_NEO_PARKED_SESSIONS_FILE", str(tmp_path / "registry.json"))
    monkeypatch.setenv("WEB_SEARCH_NEO_PROFILE_ROOT", str(tmp_path / "profiles"))
    monkeypatch.setattr(browser_tools, "_sessions", {})
    monkeypatch.setattr(owned_parking, "reap_expired", lambda: [])
    monkeypatch.setattr(persist_actions, "_ensure_watchdog", lambda *args: None)
    monkeypatch.setattr(owned_parking, "outlives_client", lambda: None)
    monkeypatch.setattr(owned_parking, "describe_driver", lambda driver: {
        "webdriver_session_id": driver.session_id, "window_handle": "original"})
    monkeypatch.setattr(persist_actions.process_probe, "detached_launch", nullcontext)
    monkeypatch.setattr(browser_tools, "_reset_session_runtime_state", lambda session: None)
    monkeypatch.setattr(owned_parking, "let_go", lambda driver: None)

    def open_page(url, session_id="default", **options):
        session = browser_tools._sessions.get(session_id)
        if session is None:
            session = browser_tools.BrowserSession(
                driver=SimpleNamespace(session_id="same-driver"), headless=True,
                profile_mode=options.get("profile_mode", "isolated"), agent_label="Example task")
            browser_tools._sessions[session_id] = session
        session.last_url, session.last_title = url, "Example page"
        session.persist = session.persist or bool(options.get("persist"))
        return {"session_id": session_id, "persist": session.persist}

    monkeypatch.setattr(browser_tools, "open_page", open_page)
    yield
    browser_tools._sessions.clear()  # no fake driver reaches the production atexit hook


@pytest.mark.parametrize("mode,persist,name,expected", [
    ("isolated", None, "research", True), ("temporary", None, "research", True),
    ("isolated", False, "research", False), ("isolated", None, "default", False),
    ("current", None, "research", False), ("attach", None, "research", False),
    ("persistent", None, "research", False),
])
def test_only_named_owned_work_persists_by_default(fake_browser, mode, persist, name, expected):
    persist_actions.open_page("https://example.test/work", session_id=name,
                              profile_mode=mode, persist=persist)
    assert browser_tools._sessions[name].persist is expected
    assert (owned_parking.read(name) is not None) is expected


def test_an_explicit_ephemeral_session_stays_ephemeral_when_reopened(fake_browser):
    persist_actions.open_page("https://example.test/first", session_id="disposable", persist=False)
    persist_actions.open_page("https://example.test/next", session_id="disposable")
    assert browser_tools._sessions["disposable"].persist is False
    assert owned_parking.read("disposable") is None


@pytest.mark.parametrize("name,persist,mode", [("returning", None, "temporary"),
    ("personal", None, None), ("returning", False, "isolated")])
def test_default_open_keeps_a_parked_owned_mode_but_never_adopts_current_implicitly(fake_browser, name, persist, mode):
    owned_parking.write("returning", {"state": "parked", "profile_mode": "temporary", "token": "fixture"})
    parking.remember("personal", {"profile_mode": "current", "tab_id": 1})
    if mode is None:
        with pytest.raises(ValueError, match="parked current Chrome"):
            extra_actions.inherited_open_options(name, None, None, None, persist=persist)
    else:
        assert extra_actions.inherited_open_options(name, None, None, None, persist=persist)["profile_mode"] == mode


def test_ephemeral_open_cannot_shadow_a_parked_named_profile(fake_browser):
    owned_parking.write("saved", {"state": "parked", "profile_mode": "isolated", "token": "unchanged"})
    before = owned_parking.read("saved")
    with pytest.raises(ValueError, match="session is parked"):
        persist_actions.open_page("https://example.test/work", session_id="saved", persist=False)
    assert owned_parking.read("saved") == before
    assert browser_tools._sessions == {}


def test_default_open_cannot_take_a_live_foreign_owner_or_rewrite_its_record(fake_browser, monkeypatch):
    owned_parking.write("busy", {"state": "live", "owner_pid": os.getpid() + 1,
                                "profile_mode": "isolated", "token": "unchanged"})
    before = owned_parking.read("busy")
    monkeypatch.setattr(owned_parking, "owner_alive", lambda record: True)
    with pytest.raises(ValueError, match="live in another MCP server"):
        persist_actions.open_page("https://example.test/work", session_id="busy", profile_mode="isolated")
    assert owned_parking.read("busy") == before
    assert "busy" not in browser_tools._sessions


def test_discovery_lists_human_names_visibility_and_safe_resume_without_a_known_id(fake_browser, monkeypatch):
    owned_parking.write("recover", {"state": "parked", "profile_mode": "isolated", "headless": True,
        "last_title": "Saved investigation", "agent_label": "Example task", "url": "https://example.test/path?token=secret"})
    owned_parking.write("foreign", {"state": "live", "owner_pid": os.getpid() + 1,
        "profile_mode": "temporary", "headless": False})
    monkeypatch.setattr(owned_parking, "owner_alive", lambda record: True)
    monkeypatch.setattr(browser_tools, "sessions_overview", lambda: {"sessions": [], "sessions_open": 0})
    rows = {row["session_id"]: row for row in persist_actions.sessions_overview()["session_directory"]}
    assert rows["recover"]["display_name"] == "Saved investigation"
    assert rows["recover"]["window_mode"] == "headless"
    assert "secret" not in rows["recover"]["last_url"]
    assert rows["recover"]["resume_action"] == {"action": "reattach", "session_id": "recover"}
    assert rows["foreign"]["window_mode"] == "visible"
    assert "resume_action" not in rows["foreign"]
    assert browser_tools._sessions == {}


def test_active_roster_keeps_the_actual_visibility_and_persistence(fake_browser):
    persist_actions.open_page("https://example.test/work", session_id="active", profile_mode="isolated")
    row = roster.session_row("active", browser_tools._sessions["active"], 300)
    assert row["persist"] is True
    assert row["profile_mode"] == "isolated" and row["headless"] is True


def test_open_schema_distinguishes_omission_from_an_explicit_ephemeral_choice():
    schema = registered_tool(main.legacy_mcp, "browser_open_page").parameters
    field = schema["properties"]["persist"]
    assert field["default"] is None
    assert {variant.get("type") for variant in field["anyOf"]} == {"boolean", "null"}


_FAKE_PROCESS = r'''
import json,sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from web_search_neo import browser_tools as b, owned_parking as o, persist_actions as p
b._sessions={}
o.reap_expired=lambda: []
p._ensure_watchdog=lambda *args: None
o.outlives_client=lambda: None
o.describe_driver=lambda driver: {"webdriver_session_id":driver.session_id,"window_handle":"original",
    "driver_pid":99999991,"driver_started":"fixture-driver","chrome_pid":99999992,"chrome_started":"fixture-chrome"}
o.let_go=lambda driver: None
p.process_probe.detached_launch=nullcontext
b._reset_session_runtime_state=lambda session: None
b.effective_max_sessions=lambda: (30,"fixture")
b.sessions_overview=lambda: {"sessions":[],"sessions_open":0}
b._page_summary=lambda driver,sid: {"session_id":sid,"driver":driver.session_id}
p.page_guards.setup_owned=lambda *args: None
def fake_open(url,session_id="default",**options):
    if session_id not in b._sessions:
        b._sessions[session_id]=b.BrowserSession(driver=SimpleNamespace(session_id="original-driver"),
            headless=False,profile_mode=options.get("profile_mode","isolated"),agent_label="Example task")
    b._sessions[session_id].last_url=url
    b._sessions[session_id].last_title="Investigation still open"
    return {"session_id":session_id}
b.open_page=fake_open
if sys.argv[1]=="open":
    p.open_page("https://example.test/work",session_id="research",profile_mode="isolated")
    data=Path(o.read("research")["profile_dir"])/"Default"/"IndexedDB"/"pending"
    data.parent.mkdir(parents=True)
    data.write_bytes(b"pending-body-kept")
    p._park_at_exit()
    print(json.dumps({"state":o.read("research")["state"] if o.read("research") else None}))
else:
    o.driver_answers=lambda record: sys.argv[1]!="resume-dead"
    o.ResumedChrome=lambda record: SimpleNamespace(session_id=record["webdriver_session_id"],
        window_handles=["original"],switch_to=SimpleNamespace(window=lambda handle: None))
    def relaunch(**options):
        return SimpleNamespace(session_id="new-driver",get=lambda url: None,
            window_handles=["original"],switch_to=SimpleNamespace(window=lambda handle: None))
    b.create_driver=relaunch
    directory=p.sessions_overview()["session_directory"]
    answer=p.reattach(directory[0]["session_id"])
    session=b._sessions["research"]
    print(json.dumps({"title":session.last_title,"url":session.last_url,"headless":session.headless,
        "reattached":answer["reattached"],"driver":answer["driver"],"resume":directory[0]["resume_action"],
        "storage":(Path(o.read("research")["profile_dir"])/"Default"/"IndexedDB"/"pending").read_text()}))
    b._sessions.clear()
'''


@pytest.mark.parametrize("resume", ["resume", "resume-dead"])
def test_default_session_is_discovered_and_recovers_the_same_profile_after_process_exit(tmp_path, resume):
    environment = {**os.environ, "WEB_SEARCH_NEO_PARKED_SESSIONS_FILE": str(tmp_path / "private-registry.json"),
                   "WEB_SEARCH_NEO_PROFILE_ROOT": str(tmp_path / "profiles")}
    root = Path(__file__).resolve().parents[1]
    results = []
    for phase in ("open", resume):
        child = subprocess.run([sys.executable, "-c", _FAKE_PROCESS, phase], cwd=root,
            env=environment, capture_output=True, text=True, timeout=30)
        assert child.returncode == 0, child.stderr
        results.append(json.loads(child.stdout.strip().splitlines()[-1]))
    assert results[0]["state"] == "parked"
    assert results[1]["reattached"] is True
    assert results[1]["driver"] == ("new-driver" if resume == "resume-dead" else "original-driver")
    assert results[1]["storage"] == "pending-body-kept"
    assert results[1]["title"] == "Investigation still open"
    assert results[1]["url"] == "https://example.test/work" and results[1]["headless"] is False
