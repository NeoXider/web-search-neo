"""Chrome's "Close site? Changes you made may not be saved" prompt must not stop an agent tab.

The pure logic lives here: option parsing, the page script (run against a small model of
the DOM in node), the session-level install/restore decisions, the companion module and
its worker wiring, and the consistency of the allowed DevTools methods. The real-browser
before/after proof is scripts/prove_beforeunload.py.
"""

from __future__ import annotations

import inspect
import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_chrome_bridge import (
    _VERIFIED_SOCKET,
    _WORKER_READY,
    _allowed_cdp_methods,
    _node_worker_eval,
    answer_error,
    requires_node,
)
from web_search_neo import browser_tools, chrome_bootstrap, main, quiet_unload
from web_search_neo.sessions.models import BrowserSession

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "chrome-extension"
NODE = shutil.which("node")


# ------------------------------------------------------------------ option parsing

@pytest.mark.parametrize("value, expected", [
    (None, None), ("", None), (True, True), (False, False), (1, True), (0, False),
    ("true", True), ("TRUE", True), (" yes ", True), ("on", True), ("1", True),
    ("false", False), ("No", False), ("off", False), ("0", False),
])
def test_keep_beforeunload_parsing(value, expected):
    assert quiet_unload.parse_keep_beforeunload(value) is expected


@pytest.mark.parametrize("value", ["maybe", "2", 2, [], {}, "truee"])
def test_keep_beforeunload_refuses_guesses(value):
    with pytest.raises(ValueError, match="keep_beforeunload"):
        quiet_unload.parse_keep_beforeunload(value)


def test_the_option_reaches_every_entry_point_with_the_quiet_default():
    for function in (browser_tools.open_page, browser_tools.attach_current_tab):
        parameter = inspect.signature(function).parameters["keep_beforeunload"]
        assert parameter.default is None  # None = unchanged; the session default is quiet
    assert BrowserSession(driver=None, headless=True).keep_beforeunload is False
    for tool in (main.browser_open_page, main.browser_attach_tab):
        assert "keep_beforeunload" in inspect.signature(tool).parameters
    assert "keep_beforeunload" in main._action_documentation()["open"]
    with pytest.raises(ValueError, match="keep_beforeunload"):
        browser_tools.open_page("https://example.test/", keep_beforeunload="sometimes")


def test_selenium_modes_accept_a_beforeunload_prompt_and_keep_the_other_defaults():
    behaviour = quiet_unload.UNHANDLED_PROMPT_BEHAVIOR
    assert behaviour["beforeUnload"] == "accept"
    assert behaviour["default"] == "dismiss and notify"  # alert/confirm/prompt unchanged
    assert set(behaviour) == {"default", "beforeUnload"}


# --------------------------------------------------- allowed DevTools methods / hash

_CDP = re.compile(r'"((?:Page|Runtime|Target|Network|Input|Browser)\.[a-z][A-Za-z]*)"')


def test_the_server_side_calls_use_only_methods_the_companion_forwards():
    source = (ROOT / "web_search_neo" / "quiet_unload.py").read_text(encoding="utf-8")
    named = set(_CDP.findall(source))
    assert named == {"Page.addScriptToEvaluateOnNewDocument", "Page.removeScriptToEvaluateOnNewDocument"}
    assert named <= _allowed_cdp_methods()


def test_answering_the_dialog_stays_inside_the_companion():
    """The extension answers the prompt itself, so the peer never gains the method."""
    assert "Page.handleJavaScriptDialog" not in _allowed_cdp_methods()
    module = (EXTENSION / "quiet-unload.js").read_text(encoding="utf-8")
    assert '"Page.handleJavaScriptDialog"' in module
    assert 'params?.type !== "beforeunload"' in module  # alert/confirm/prompt are never answered


def test_new_companion_modules_are_hashed_and_versions_agree():
    for name in ("quiet-unload.js", "tab-groups.js"):
        assert name in chrome_bootstrap.CODE_FILES
        assert (EXTENSION / name).is_file()
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == chrome_bootstrap.expected_extension_version() == "1.31.1"
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version = "1\.31\.1"', pyproject, re.M)
    from web_search_neo import __version__
    assert __version__ == "1.31.1"
    assert chrome_bootstrap.expected_code_hash()


# ------------------------------------------------- the page script, in a modelled DOM

_MODEL = r"""
const vm = require('node:vm');
const fs = require('node:fs');
const sources = JSON.parse(fs.readFileSync(0, 'utf8'));

// What decides whether Chrome asks "Close site?": a beforeunload event that was
// cancelled, got a returnValue, or whose onbeforeunload handler returned a value.
function makeWindow() {
  const listeners = [];
  class EventTarget {
    addEventListener(type, fn, capture) { listeners.push({type, fn, capture: Boolean(capture)}); }
    removeEventListener(type, fn, capture) {
      const index = listeners.findIndex(l => l.type === type && l.fn === fn && l.capture === Boolean(capture));
      if (index >= 0) listeners.splice(index, 1);
    }
  }
  const win = new EventTarget();
  win.window = win;
  win.frames = [];
  win.Proxy = Proxy; win.Reflect = Reflect;
  class Event {
    constructor(type) { this.type = type; this._cancelled = false; this._stopped = false; }
    preventDefault() { this._cancelled = true; }
    stopImmediatePropagation() { this._stopped = true; }
  }
  class BeforeUnloadEvent extends Event {}
  Object.defineProperty(BeforeUnloadEvent.prototype, 'returnValue', {
    configurable: true, enumerable: true,
    get() { return this._rv || ''; }, set(value) { this._rv = String(value); this._rvSet = true; },
  });
  let slot = null;
  Object.defineProperty(win, 'onbeforeunload', {
    configurable: true, enumerable: true, get() { return slot; }, set(value) { slot = value; },
  });
  class HTMLBodyElement {}
  Object.defineProperty(HTMLBodyElement.prototype, 'onbeforeunload', {
    configurable: true, enumerable: true,
    get() { return slot; }, set(value) { slot = value; },   // forwards to the window's slot, natively
  });
  Object.assign(win, {EventTarget, Event, BeforeUnloadEvent, HTMLBodyElement, HTMLFrameSetElement: class {}});
  // Chrome 158 runs listeners in registration order on a window, capture or not.
  win.fire = () => {
    const event = new BeforeUnloadEvent('beforeunload');
    for (const l of [...listeners].filter(l => l.type === 'beforeunload')) {
      if (event._stopped) break;
      l.fn.call(win, event);
    }
    if (!event._stopped && slot) {
      const result = slot.call(win, event);
      if (result !== undefined && result !== null) { event._rv = String(result); event._rvSet = true; }
    }
    return {prompt: event._cancelled || Boolean(event._rvSet)};
  };
  win.listenerCount = () => listeners.filter(l => l.type === 'beforeunload').length;
  return win;
}
const run = (win, source) => { vm.createContext(win); return vm.runInContext(source, win); };
"""


def _model(body: str) -> dict:
    script = _MODEL + f"\nconst out = (() => {{\n{body}\n}})();\nprocess.stdout.write(JSON.stringify(out));\n"
    completed = subprocess.run(
        [NODE, "-e", script], input=json.dumps({"quiet": quiet_unload.QUIET_SCRIPT,
                                                "restore": quiet_unload.RESTORE_SCRIPT}),
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


needs_node = pytest.mark.skipif(NODE is None, reason="node is required to model the page script")


@needs_node
def test_a_handler_registered_before_the_script_no_longer_prompts():
    """The Gmail case: the tab was already open, the page's handlers already live."""
    outcome = _model("""
      const win = makeWindow();
      win.addEventListener('beforeunload', e => { e.preventDefault(); e.returnValue = ''; });
      win.addEventListener('beforeunload', e => { e.returnValue = 'x'; }, true);
      win.onbeforeunload = () => '';
      const before = win.fire();
      run(win, sources.quiet);
      const after = win.fire();
      return {before, after, marker: typeof win.__wsnQuietUnload};
    """)
    assert outcome["before"] == {"prompt": True}
    assert outcome["after"] == {"prompt": False}
    assert outcome["marker"] == "object"


@needs_node
def test_handlers_added_after_the_script_are_neutralised_too():
    """A timer, the first keystroke or a framework registering late."""
    outcome = _model("""
      const win = makeWindow();
      run(win, sources.quiet);
      win.addEventListener('beforeunload', e => { e.preventDefault(); e.returnValue = ''; });
      win.addEventListener('beforeunload', e => { e.returnValue = 'x'; });
      win.onbeforeunload = () => 'leave?';
      const body = new win.HTMLBodyElement();
      body.onbeforeunload = () => 'still?';
      return {prompt: win.fire(), held: typeof win.onbeforeunload};
    """)
    assert outcome["prompt"] == {"prompt": False}
    assert outcome["held"] == "function"  # the page can still read back what it set


@needs_node
def test_the_script_is_idempotent_and_restore_gives_the_page_its_own_prompt_back():
    outcome = _model("""
      const win = makeWindow();
      win.addEventListener('beforeunload', e => { e.preventDefault(); });
      win.onbeforeunload = () => '';
      run(win, sources.quiet);
      const quiet = win.fire();
      const once = win.listenerCount();
      run(win, sources.quiet);
      const twice = win.listenerCount();
      const restored = run(win, sources.restore);
      const back = win.fire();
      const again = run(win, sources.restore);
      return {quiet, once, twice, restored, back, again, marker: typeof win.__wsnQuietUnload};
    """)
    assert outcome["quiet"] == {"prompt": False}
    assert outcome["once"] == outcome["twice"] == 2  # the page's listener plus ours, never ours twice
    assert outcome["restored"] == 1
    assert outcome["back"] == {"prompt": True}
    assert outcome["again"] == 0 and outcome["marker"] == "undefined"


@needs_node
def test_only_beforeunload_events_are_touched():
    outcome = _model("""
      const win = makeWindow();
      run(win, sources.quiet);
      const other = new win.Event('submit');
      other.preventDefault();
      return {submitCancelled: other._cancelled};
    """)
    assert outcome["submitCancelled"] is True  # a real preventDefault still works
    source = quiet_unload.QUIET_SCRIPT
    assert "alert" not in source and "confirm" not in source and "prompt" not in source.replace("beforeunload", "")


# ------------------------------------------------------------- session-level decisions

class _Selenium:
    """A driver with the WebDriver CDP surface and no companion."""

    def __init__(self, fail: bool = False):
        self.calls, self.scripts, self.fail = [], [], fail

    def execute_cdp_cmd(self, command, params):
        self.calls.append((command, params))
        if self.fail:
            raise RuntimeError("target closed")
        return {"identifier": f"s{len(self.calls)}"}

    def execute_script(self, script, *args):
        self.scripts.append(script)
        if self.fail:
            raise RuntimeError("target closed")


class _Companion(_Selenium):
    is_extension_bridge = True
    tab_id = 7

    def __init__(self, refuse: str | None = None):
        super().__init__()
        self.requests, self.refuse = [], refuse
        driver = self

        class Bridge:
            def request(self, method, params, timeout=None):
                driver.requests.append((method, params))
                if driver.refuse:
                    raise RuntimeError(driver.refuse)
                return {"enabled": True}

        self.bridge = Bridge()


def _session(driver, **fields):
    return BrowserSession(driver=driver, headless=True, **fields)


def test_a_selenium_session_registers_once_runs_in_the_live_page_and_restores():
    driver = _Selenium()
    session = _session(driver)
    quiet_unload.setup(session)
    quiet_unload.setup(session)  # a second open on the same tab
    registered = [c for c in driver.calls if c[0] == "Page.addScriptToEvaluateOnNewDocument"]
    assert len(registered) == 1 and registered[0][1]["source"] == quiet_unload.QUIET_SCRIPT
    assert driver.scripts == [quiet_unload.QUIET_SCRIPT] * 2  # the loaded document, each time
    assert session.quiet_unload_via == "cdp" and session.quiet_unload_script_id == "s1"
    quiet_unload.restore(session)
    assert ("Page.removeScriptToEvaluateOnNewDocument", {"identifier": "s1"}) in driver.calls
    assert driver.scripts[-1] == quiet_unload.RESTORE_SCRIPT
    assert session.quiet_unload_script_id is None and session.quiet_unload_via is None


def test_keep_beforeunload_installs_nothing_and_takes_an_earlier_guard_off():
    driver = _Selenium()
    session = _session(driver, keep_beforeunload=True)
    quiet_unload.setup(session)
    assert driver.calls == [] and driver.scripts == []
    session = _session(driver)
    quiet_unload.setup(session)
    session.keep_beforeunload = True
    quiet_unload.setup(session)  # the caller changed its mind on a later open
    assert driver.scripts[-1] == quiet_unload.RESTORE_SCRIPT and session.quiet_unload_script_id is None


def test_a_companion_tab_is_marked_through_the_companion_with_the_script():
    driver = _Companion()
    session = _session(driver, profile_mode="current")
    quiet_unload.setup(session)
    method, params = driver.requests[0]
    assert method == "tabs.quietUnload"
    assert params == {"tabId": 7, "enabled": True, "source": quiet_unload.QUIET_SCRIPT}
    assert driver.calls == [] and session.quiet_unload_via == "companion"
    quiet_unload.restore(session)
    assert driver.requests[-1] == ("tabs.quietUnload", {
        "tabId": 7, "enabled": False, "restore_source": quiet_unload.RESTORE_SCRIPT})


def test_an_older_companion_falls_back_to_the_page_script_over_cdp():
    driver = _Companion(refuse="Error: Unknown bridge method: tabs.quietUnload")
    session = _session(driver, profile_mode="current")
    quiet_unload.setup(session)
    assert session.quiet_unload_via == "cdp"
    assert [c[0] for c in driver.calls] == ["Page.addScriptToEvaluateOnNewDocument"]
    assert driver.scripts == [quiet_unload.QUIET_SCRIPT]


def test_a_new_tab_forgets_the_registrations_of_the_old_one():
    driver = _Selenium()
    session = _session(driver, quiet_unload_script_id="old", quiet_unload_via="cdp")
    quiet_unload.setup(session, fresh_tab=True)
    assert session.quiet_unload_script_id == "s1"  # registered again, not skipped as "already done"


def test_the_guard_never_fails_a_session():
    session = _session(_Selenium(fail=True))
    quiet_unload.setup(session)  # nothing raised
    quiet_unload.restore(session)
    assert session.quiet_unload_script_id is None


def test_the_parked_session_carries_the_choice_across_processes():
    from web_search_neo import persist_actions
    for name in ("keep_beforeunload", "quiet_unload_script_id", "quiet_unload_via"):
        assert name in persist_actions._CARRIED


# ------------------------------------------------------------ the companion's own module

_MODULE = (EXTENSION / "quiet-unload.js").as_uri()


def _module_eval(body: str):
    script = (
        f'import {{createQuietUnload}} from {json.dumps(_MODULE)};\n'
        "const calls = [];\n"
        "let counter = 0;\n"
        "const send = async (tabId, method, params) => {\n"
        "  calls.push([tabId, method, params]);\n"
        "  return method === 'Page.addScriptToEvaluateOnNewDocument' ? {identifier: 'id' + (++counter)} : {};\n"
        "};\n"
        "let attaches = 0;\n"
        "let quiet;\n"
        "const ensure = async tabId => { attaches += 1; if (attaches === 1) await quiet.afterAttach(tabId); };\n"
        "quiet = createQuietUnload({send, ensure});\n"
        f"const result = await (async () => {{\n{body}\n}})();\n"
        "process.stdout.write(JSON.stringify(result ?? null));\n"
    )
    completed = subprocess.run([NODE, "--input-type=module", "-e", script],
                               capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


@requires_node
def test_the_companion_arms_a_marked_tab_once_and_answers_only_beforeunload():
    outcome = _module_eval("""
      const first = await quiet.enable(7, "GUARD");
      const armed = calls.map(c => [c[0], c[1]]);
      calls.length = 0;
      const prompt = await quiet.onDialog(7, {type: "beforeunload"});
      const alert = await quiet.onDialog(7, {type: "alert"});
      const stranger = await quiet.onDialog(8, {type: "beforeunload"});
      return {first, armed, prompt, alert, stranger, answers: calls.map(c => [c[0], c[1], c[2]])};
    """)
    # One registration and one evaluate of the live document, not two of each.
    assert outcome["armed"] == [[7, "Page.addScriptToEvaluateOnNewDocument"], [7, "Runtime.evaluate"]]
    assert outcome["first"] == {"enabled": True, "id": 7, "script_id": "id1"}
    assert outcome["prompt"] is True and outcome["alert"] is False and outcome["stranger"] is False
    assert outcome["answers"] == [[7, "Page.handleJavaScriptDialog", {"accept": True}]]


@requires_node
def test_a_detached_tab_stays_marked_and_is_armed_again_on_the_next_attach():
    outcome = _module_eval("""
      await quiet.enable(7, "GUARD");
      quiet.detached(7);
      const stillMarked = quiet.has(7);
      calls.length = 0;
      await quiet.afterAttach(7);
      const rearmed = calls.map(c => c[1]);
      const saved = quiet.serialize();
      const second = (() => { return null; })();
      return {stillMarked, rearmed, saved};
    """)
    assert outcome["stillMarked"] is True
    assert outcome["rearmed"] == ["Page.addScriptToEvaluateOnNewDocument", "Runtime.evaluate"]
    assert outcome["saved"][0][0] == 7 and outcome["saved"][0][1]["source"] == "GUARD"


@requires_node
def test_disable_and_forget_take_the_mark_off():
    outcome = _module_eval("""
      await quiet.enable(7, "GUARD");
      await quiet.enable(9, "GUARD");
      calls.length = 0;
      const off = await quiet.disable(7, "RESTORE");
      const removed = calls.map(c => [c[1], c[2]]);
      quiet.forget(9);
      return {off, removed, seven: quiet.has(7), nine: quiet.has(9),
        afterwards: await quiet.onDialog(7, {type: "beforeunload"})};
    """)
    assert outcome["off"] == {"enabled": False, "id": 7, "was_enabled": True}
    assert outcome["removed"][0] == ["Page.removeScriptToEvaluateOnNewDocument", {"identifier": "id1"}]
    assert outcome["removed"][1][0] == "Runtime.evaluate" and outcome["removed"][1][1]["expression"] == "RESTORE"
    assert outcome["seven"] is False and outcome["nine"] is False and outcome["afterwards"] is False


@requires_node
def test_the_command_needs_a_tab_and_the_script():
    outcome = _module_eval("""
      const errors = [];
      for (const args of [[undefined, "x"], [7, ""], [-1, "x"]]) {
        try { await quiet.enable(...args); errors.push("accepted"); }
        catch (error) { errors.push(String(error.message)); }
      }
      return errors;
    """)
    assert all("tabs.quietUnload" in message for message in outcome)


# ------------------------------------------------------------------ worker wiring

@requires_node
def test_the_worker_marks_a_tab_rearms_it_after_a_detach_and_answers_only_its_prompts():
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFIED_SOCKET + """
        const socket = await openSocket();
        const calls = [];
        let nextId = 0;
        chrome.debugger.sendCommand = async (target, method, params) => {
          calls.push([target.tabId, method, params]);
          return method === "Page.addScriptToEvaluateOnNewDocument" ? {identifier: "reg" + (++nextId)} : {};
        };
        const mark = await ask(socket, "tabs.quietUnload", {tabId: 7, source: "GUARD()"});
        const armed = calls.filter(c => c[1] === "Page.addScriptToEvaluateOnNewDocument" || (c[1] === "Runtime.evaluate" && c[2].expression === "GUARD()"))
          .map(c => c[1]);
        const dialog = (tabId, type) => globalThis.__fire("debuggerEvent",
          {tabId}, "Page.javascriptDialogOpening", {type, message: "m"});
        calls.length = 0;
        dialog(7, "beforeunload"); dialog(7, "alert"); dialog(8, "beforeunload");
        await globalThis.__sleep(30);
        const answered = calls.filter(c => c[1] === "Page.handleJavaScriptDialog").map(c => c[0]);
        // The user presses Cancel on the debugging banner: the debugger session, and the
        // page scripts registered in it, are gone; the mark is not.
        globalThis.__fire("debuggerDetach", {tabId: 7}, "canceled_by_user");
        calls.length = 0;
        await ask(socket, "debugger.attach", {tabId: 7});
        const rearmed = calls.filter(c => c[1] === "Page.addScriptToEvaluateOnNewDocument" || (c[1] === "Runtime.evaluate" && c[2].expression === "GUARD()")).map(c => c[1]);
        const stored = globalThis.__session().bridge_state.quietUnload;
        calls.length = 0;
        const off = await ask(socket, "tabs.quietUnload", {tabId: 7, enabled: false, restore_source: "BACK()"});
        const removal = calls.map(c => [c[1], (c[2] || {}).expression || (c[2] || {}).identifier]);
        globalThis.__fire("tabRemoved", 7);
        return {mark, armed, answered, rearmed, stored, off, removal};
        """
    )
    assert answer_error(outcome["mark"]) is None and outcome["mark"]["result"]["enabled"] is True
    assert outcome["armed"] == ["Page.addScriptToEvaluateOnNewDocument", "Runtime.evaluate"]
    assert outcome["answered"] == [7]  # not the alert, not the unmarked tab
    assert outcome["rearmed"] == ["Page.addScriptToEvaluateOnNewDocument", "Runtime.evaluate"]
    assert outcome["stored"][0][0] == 7  # survives a worker eviction
    assert answer_error(outcome["off"]) is None and outcome["off"]["result"]["was_enabled"] is True
    assert ["Runtime.evaluate", "BACK()"] in outcome["removal"]


@requires_node
def test_the_worker_does_not_mark_tabs_nobody_asked_about():
    outcome = _node_worker_eval(
        _WORKER_READY + _VERIFIED_SOCKET + """
        const socket = await openSocket();
        const calls = [];
        chrome.debugger.sendCommand = async (target, method, params) => { calls.push(method); return {}; };
        await ask(socket, "debugger.attach", {tabId: 5});
        globalThis.__fire("debuggerEvent", {tabId: 5}, "Page.javascriptDialogOpening", {type: "beforeunload"});
        await globalThis.__sleep(30);
        return {calls};
        """
    )
    assert "Page.handleJavaScriptDialog" not in outcome["calls"]
    assert "Page.addScriptToEvaluateOnNewDocument" not in outcome["calls"]


def test_each_selenium_window_keeps_its_own_registration_and_a_new_one_gets_set_up():
    from web_search_neo.sessions import windows

    session = _session(_Selenium())
    session.quiet_unload_script_id = "window-a"
    windows._save_state(session, "A")
    never_set_up = windows._load_state(session, "B")  # a window the page opened
    assert never_set_up is True and session.quiet_unload_script_id is None
    quiet_unload.setup(session)  # what tab_actions._prepare_tab does for it
    assert session.quiet_unload_script_id == "s1"
    windows._save_state(session, "B")
    assert windows._load_state(session, "A") is False
    assert session.quiet_unload_script_id == "window-a"
