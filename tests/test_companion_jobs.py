"""The companion's idle-tab auto-close and its macro jobs (jobs.js): Stop and ask answers ride
back on the server's own jobsReport, background jobs' tabs wear the padlock."""

from __future__ import annotations

from test_agent_activity import _BADGE_WORLD, _VERIFY
from test_chrome_bridge import _WORKER_READY, _node_worker_eval, requires_node

_JOBS_WORLD = _BADGE_WORLD + """
const removed = [];
globalThis.__removed = removed;
chrome.tabs.get = async tabId => ({id: tabId, windowId: 5, active: tabId === 72, pinned: tabId === 78, audible: tabId === 80,
                                   title: "Tab " + tabId, status: "complete",
                                   url: tabId === 77 ? "https://example.test/work" : "about:blank"});
chrome.tabs.remove = async tabId => { removed.push(tabId); };
const activationHandlers = [];
chrome.tabs.onActivated = {addListener: handler => { activationHandlers.push(handler); }};
globalThis.__activate = event => activationHandlers.forEach(handler => handler(event));
chrome.windows.get = async windowId => ({id: windowId, focused: true});
const notes = [];
globalThis.__notes = notes;
chrome.notifications = {
  create: (id, options, done) => { notes.push({id, ...options}); if (done) done(); },
  clear: () => {},
  // Chrome calls every listener (nodes.js listens for its pairing buttons too).
  onButtonClicked: {addListener: handler => {
    const previous = globalThis.__noteClick;
    globalThis.__noteClick = (id, index) => { if (previous) previous(id, index); handler(id, index); };
  }},
};
"""


@requires_node
def test_an_idle_tab_the_agent_opened_is_closed_and_nothing_else() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFY + """
        globalThis.__activate({tabId: 79});
        await openSocket();
        await globalThis.__sleep(40);
        globalThis.__fire("alarm", {name: "agent-activity-sweep"});
        await globalThis.__sleep(60);
        const settings = await globalThis.__message({type: "companion.autoClose"});
        const off = await globalThis.__message({type: "companion.autoClose", settings: {enabled: false, minutes: 3}});
        return {removed: globalThis.__removed, settings, off};
        """,
        prelude=_JOBS_WORLD + """
        chrome.debugger.getTargets = async () => [{tabId: 74, attached: true}];
        const old = Date.now() - 61 * 60 * 1000;
        const run = "browser-run";
        globalThis.__seedSession({browser_run: run, agent_activity: {activity: {
          "70": {tabId: 70, at: old, agent: "a", pid: 1, method: "tabs.create", created: true, unfinishedRun: run},
          "71": {tabId: 71, at: old, agent: "a", pid: 1, method: "cdp.send", claim: null, created: false},
          "72": {tabId: 72, at: old, agent: "a", pid: 1, method: "tabs.create", created: true, unfinishedRun: run},
          "73": {tabId: 73, at: Date.now() - 5 * 60 * 1000, agent: "a", pid: 1, method: "tabs.create", claim: null,
                 created: true, unfinishedRun: run},
          "74": {tabId: 74, at: old, agent: "b", pid: 2, method: "tabs.create", created: true, unfinishedRun: run},
          "75": {tabId: 75, at: old, agent: "a", pid: 1, method: "debugger.detach", created: true},
          "76": {tabId: 76, at: old, agent: "a", pid: 1, method: "tabs.create", created: true, unfinishedRun: "old-run"},
          "77": {tabId: 77, at: old, agent: "a", pid: 1, method: "tabs.create", created: true, unfinishedRun: run},
          "78": {tabId: 78, at: old, agent: "a", pid: 1, method: "tabs.create", created: true, unfinishedRun: run},
          "79": {tabId: 79, at: old, agent: "a", pid: 1, method: "tabs.create", created: true, unfinishedRun: run},
          "80": {tabId: 80, at: old, agent: "a", pid: 1, method: "tabs.create", created: true, unfinishedRun: run},
        }, retired: []}});
        """,
    )
    # 70 is an abandoned blank launch. 75 can be parked or held with its debugger
    # detached, 76 is from another browser run, 77 has content and 79 was activated.
    assert outcome["removed"] == [70]
    assert outcome["settings"] == {"enabled": True, "minutes": 60}
    # Off is remembered, and the minutes are kept within 6 min .. 24 h.
    assert outcome["off"] == {"enabled": False, "minutes": 6}


@requires_node
def test_sweep_retries_a_protected_agent_tab_after_popup_read() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFY + """
        await openSocket();
        await globalThis.__sleep(50);
        await globalThis.__message({type: "companion.agentTabs"});
        const before = [...globalThis.__removed];
        chrome.debugger.getTargets = async () => [];
        globalThis.__fire("alarm", {name: "agent-activity-sweep"});
        await globalThis.__sleep(60);
        return {before, after: globalThis.__removed};
        """,
        prelude=_JOBS_WORLD + """
        chrome.debugger.getTargets = async () => [{tabId: 74, attached: true}];
        const old = Date.now() - 61 * 60 * 1000;
        globalThis.__seedSession({browser_run: "browser-run", agent_activity: {activity: {
          "74": {tabId: 74, at: old, agent: "a", pid: 1, method: "tabs.create", created: true, unfinishedRun: "browser-run"},
          "75": {tabId: 75, at: old, agent: "a", pid: 1, method: "cdp.send", created: false},
        }, retired: []}});
        """,
    )
    assert outcome == {"before": [], "after": [74]}


@requires_node
def test_sweep_keeps_tabs_the_user_pinned_or_activated_during_inspection() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFY + """
        globalThis.__tabUpdated(70, {pinned: true});
        globalThis.__tabUpdated(70, {pinned: false});
        await openSocket();
        globalThis.__fire("alarm", {name: "agent-activity-sweep"});
        await globalThis.__waitFor(() => globalThis.__removed.includes(73), "unclaimed control");
        globalThis.__fire("alarm", {name: "agent-activity-sweep"});
        await globalThis.__sleep(40);
        return globalThis.__removed;
        """,
        prelude=_JOBS_WORLD + """
        chrome.debugger.getTargets = async () => [];
        const getTab = chrome.tabs.get;
        let activated = false;
        chrome.tabs.get = async id => {
          const tab = await getTab(id);
          if (id === 71 && !activated) {
            activated = true;
            globalThis.__activate({tabId: id});
          }
          return tab;
        };
        const activity = {};
        for (const tabId of [70, 71, 73])
          activity[tabId] = {tabId, at: Date.now() - 4_000_000, created: true, unfinishedRun: "browser-run"};
        globalThis.__seedSession({browser_run: "browser-run", agent_activity: {activity, retired: []}});
        """,
    )
    assert outcome == [73]


@requires_node
def test_sweep_requires_a_readable_current_preference_before_removal() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFY + """
        await openSocket();
        const fire = async () => {
          globalThis.__fire("alarm", {name: "agent-activity-sweep"});
          await globalThis.__sleep(45);
          return [...globalThis.__removed];
        };
        const unreadable = await fire();
        globalThis.__readable = true;
        globalThis.__duringGet = {enabled: false, minutes: 60};
        const disabled = await fire();
        globalThis.__duringGet = {enabled: true, minutes: 180};
        const extended = await fire();
        globalThis.__duringGet = {enabled: true, minutes: 60};
        const allowed = await fire();
        return {unreadable, disabled, extended, allowed};
        """,
        prelude=_JOBS_WORLD + """
        chrome.debugger.getTargets = async () => [];
        const localGet = chrome.storage.local.get;
        chrome.storage.local.get = async key => {
          if (key === "auto_close_tabs" && !globalThis.__readable) throw new Error("synthetic read failure");
          return localGet(key);
        };
        const getTab = chrome.tabs.get;
        chrome.tabs.get = async id => {
          if (globalThis.__duringGet) globalThis.__seedLocal({auto_close_tabs: globalThis.__duringGet});
          return getTab(id);
        };
        globalThis.__seedSession({browser_run: "browser-run", agent_activity: {activity: {
          "70": {tabId: 70, at: Date.now() - 4_000_000, created: true, unfinishedRun: "browser-run"},
        }, retired: []}});
        """,
    )
    assert outcome == {"unreadable": [], "disabled": [], "extended": [], "allowed": [70]}


@requires_node
def test_sweep_waits_for_the_bridge_and_respects_take_over() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFY + """
        const sweep = () => globalThis.__fire("alarm", {name: "agent-activity-sweep"});
        sweep();
        await globalThis.__sleep(40);
        const disconnected = [...globalThis.__removed];
        await openSocket();
        await globalThis.__message({type: "companion.setPaused", paused: true});
        sweep();
        await globalThis.__sleep(40);
        const paused = [...globalThis.__removed];
        await globalThis.__message({type: "companion.setPaused", paused: false});
        sweep();
        await globalThis.__waitFor(() => globalThis.__removed.length > 0, "cleanup after Resume");
        return {disconnected, paused, resumed: globalThis.__removed};
        """,
        prelude=_JOBS_WORLD + """
        chrome.debugger.getTargets = async () => [];
        globalThis.__seedSession({browser_run: "browser-run", agent_activity: {activity: {
          "74": {tabId: 74, at: Date.now() - 4_000_000, agent: "a", created: true, unfinishedRun: "browser-run"},
        }, retired: []}});
        """,
    )
    assert outcome == {"disconnected": [], "paused": [], "resumed": [74]}


@requires_node
def test_failed_blank_launch_is_remembered_but_a_delivered_launch_is_preserved() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFY + """
        const socket = await openSocket();
        const failed = await run(socket, "lost", "tabs.create", {}, {label: "qa"});
        chrome.tabs.group = async () => 10;
        const opened = await run(socket, "opened", "tabs.create", {}, {label: "qa"});
        const read = async () => (await chrome.storage.session.get("agent_activity")).agent_activity.activity;
        await globalThis.__sleep(40);
        const activities = await read();
        const unfinished = Object.values(activities).filter(entry => entry.unfinishedRun).map(entry => entry.tabId);
        for (const entry of Object.values(activities)) entry.at -= 4_000_000;
        globalThis.__fire("alarm", {name: "agent-activity-sweep"});
        await globalThis.__waitFor(() => globalThis.__removed.length > 0, "cleanup");
        return {error: failed.error, opened: opened.result.id, unfinished, removed: globalThis.__removed};
        """,
        prelude=_JOBS_WORLD + """
        let nextTab = 81;
        chrome.tabs.create = async () => ({id: nextTab++});
        chrome.tabs.group = async () => { throw new Error("Synthetic Chrome group failure"); };
        chrome.tabGroups.update = async () => {};
        chrome.windows.getAll = async () => [{id: 5, focused: true}];
        chrome.debugger.getTargets = async () => [];
        """,
    )
    assert outcome == {"error": "Error: Synthetic Chrome group failure", "opened": 82, "unfinished": [81], "removed": [81]}


@requires_node
def test_a_jobs_report_lists_jobs_and_carries_stop_and_answers_back() -> None:
    outcome = _node_worker_eval(
        _WORKER_READY
        + _VERIFY
        + """
        const socket = await openSocket();
        const job = (id, state, extra = {}) => ({job_id: id, macro: "m-" + id, state, background: true,
                                                started_at: 1, running_seconds: 3, tab_ids: [33], ...extra});
        const first = await run(socket, "r1", "companion.jobsReport",
          {pid: 900, jobs: [job("j1", "running"), job("j2", "waiting", {question: {text: "Go?", options: ["yes", "no"]}})]});
        const listed = await globalThis.__message({type: "companion.jobs"});
        await globalThis.__message({type: "companion.cancelJob", job_id: "j1"});
        globalThis.__noteClick("wsn-ask-j2", 0);
        await globalThis.__sleep(20);
        const second = await run(socket, "r2", "companion.jobsReport",
          {pid: 900, jobs: [job("j1", "running"), job("j2", "waiting", {question: {text: "Go?", options: ["yes", "no"]}})]});
        const third = await run(socket, "r3", "companion.jobsReport",
          {pid: 900, jobs: [job("j1", "cancelled"), job("j2", "done")]});
        await run(socket, "t1", "tabs.get", {tabId: 33}, {label: "main.py#1"});
        await globalThis.__sleep(20);
        const wrench = globalThis.__badges.filter(c => c.tabId === 33 && c.kind === "text").at(-1);
        return {first, listed, second, third, notes: globalThis.__notes, wrench};
        """,
        prelude=_JOBS_WORLD,
    )
    assert outcome["first"]["result"] == {"cancel": [], "answers": {}}
    rows = outcome["listed"]["jobs"]
    assert [row["job_id"] for row in rows] == ["j1", "j2"] or [row["job_id"] for row in rows] == ["j2", "j1"]
    # Stop pressed in the popup and "yes" pressed on the notification travel back on the next report.
    assert outcome["second"]["result"] == {"cancel": ["j1"], "answers": {"j2": "yes"}}
    assert outcome["third"]["result"] == {"cancel": [], "answers": {}}
    ids = [note["id"] for note in outcome["notes"]]
    assert "wsn-ask-j2" in ids and "wsn-job-j1" in ids
    ask = next(note for note in outcome["notes"] if note["id"] == "wsn-ask-j2")
    assert [button["title"] for button in ask["buttons"]] == ["yes", "no"]
    # The tab a background job drove wears the padlock on the toolbar badge.
    assert outcome["wrench"]["text"] == "\U0001f512"
