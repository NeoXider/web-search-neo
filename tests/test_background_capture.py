import subprocess
import json
import urllib.request
from pathlib import Path

import pytest


def test_background_frame_lifecycle_and_isolation():
    module = (Path(__file__).resolve().parents[1] / 'chrome-extension/background-capture.js').as_uri()
    script = r'''
import assert from 'node:assert/strict';
import {createBackgroundCapture} from '__MODULE__';
function event() { const callbacks = new Set(); return {addListener: fn => callbacks.add(fn), removeListener: fn => callbacks.delete(fn), emit: (...args) => [...callbacks].forEach(fn=>fn(...args)), get count(){return callbacks.size}}; }
function fixture(mode='success') {
 const calls=[], api={onEvent:event(),onDetach:event(),sendCommand:async(target,method,params)=>{
  calls.push(method);
  if(method==='Page.startScreencast') {
   if(mode==='busy') { api.onEvent.emit(target,'Page.screencastFrame',{sessionId:7,data:'other-recording'}); throw Error('Screencast is already active'); }
   if(mode==='success') {api.onEvent.emit({tabId:99},'Page.screencastFrame',{sessionId:2,data:'wrong-tab'});api.onEvent.emit(target,'Page.screencastFrame',{sessionId:1,data:'fresh-png'});}
  }
 }};
 return {api,calls,capture:createBackgroundCapture(api,20)};
}
const ok=fixture();
assert.deepEqual(await ok.capture(1),{data:'fresh-png'});
assert.deepEqual(ok.calls,['Page.startScreencast','Page.screencastFrameAck','Page.stopScreencast']);
assert.equal(ok.api.onEvent.count,0);assert.equal(ok.api.onDetach.count,0);
assert.deepEqual(await ok.capture(1),{data:'fresh-png'});
const busy=fixture('busy');await assert.rejects(busy.capture(1),/already active/);
assert.deepEqual(busy.calls,['Page.startScreencast']);assert.equal(busy.api.onEvent.count,0);
const slow=fixture('slow'), first=slow.capture(1);
await assert.rejects(slow.capture(1),/pending/);
await assert.rejects(first,/do not call show/);
assert.deepEqual(slow.calls,['Page.startScreencast','Page.stopScreencast']);
assert.equal(slow.api.onEvent.count,0);
const detached=fixture('slow'), p=detached.capture(1);await new Promise(r=>setImmediate(r));
detached.api.onDetach.emit({tabId:1});await assert.rejects(p,/detached/);
assert.deepEqual(detached.calls,['Page.startScreencast','Page.stopScreencast']);
const late=fixture('slow');let finishStart,finishStop;
late.api.sendCommand=async(target,method)=>{late.calls.push(method);if(method==='Page.startScreencast')await new Promise(r=>finishStart=r);if(method==='Page.stopScreencast')await new Promise(r=>finishStop=r);};
const lateCapture=createBackgroundCapture(late.api,10,10);
await assert.rejects(lateCapture(1),/no frame/);
await assert.rejects(lateCapture(1),/pending/);
finishStart();await new Promise(r=>setImmediate(r));
assert.equal(late.calls.at(-1),'Page.stopScreencast');
await assert.rejects(lateCapture(1),/pending/);
finishStop();await new Promise(r=>setImmediate(r));
const stuck=fixture();const normalSend=stuck.api.sendCommand;
stuck.api.sendCommand=(target,method,params)=>method==='Page.stopScreencast'?new Promise(()=>{}):normalSend(target,method,params);
const bounded=createBackgroundCapture(stuck.api,20,10);
assert.deepEqual(await bounded(1),{data:'fresh-png'});
await assert.rejects(bounded(1),/pending/);
const ack=fixture();const ackSend=ack.api.sendCommand;
ack.api.sendCommand=(target,method,params)=>method==='Page.screencastFrameAck'?Promise.reject(Error('ack failed')):ackSend(target,method,params);
await assert.rejects(ack.capture(1),/ack failed/);
assert.equal(ack.calls.at(-1),'Page.stopScreencast');
'''.replace('__MODULE__', module)
    result = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.fixture
def cdp_browser():
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service
    from web_search_neo import browser_tools

    # Give the tests a private CDP endpoint on an isolated headless Chrome.
    options = Options()
    options.add_argument('--headless=new')
    options.add_argument('--remote-debugging-port=0')
    cached = browser_tools._latest_cached_chromedriver()
    driver = webdriver.Chrome(options=options, service=Service(
        executable_path=str(cached) if cached else None, popen_kw=browser_tools._driver_popen_kwargs()
    ))
    try:
        yield driver
    finally:
        driver.quit()


def _cdp_targets(driver):
    address = driver.capabilities['goog:chromeOptions']['debuggerAddress']
    with urllib.request.urlopen(f'http://{address}/json/list', timeout=5) as response:
        return json.load(response)


def test_real_chrome_returns_two_fresh_background_frames(local_site, cdp_browser):
    cdp_browser.get(local_site.base_url)
    targets = _cdp_targets(cdp_browser)
    target = next(row for row in targets if row.get('type') == 'page' and row.get('url', '').startswith(local_site.base_url))
    module = (Path(__file__).resolve().parents[1] / 'chrome-extension/background-capture.js').as_uri()
    script = r'''
import assert from 'node:assert/strict';
import {createBackgroundCapture} from '__MODULE__';
const ws = new WebSocket(process.argv[1]), requests = new Map(); let seq=0;
const listeners=new Set();
ws.addEventListener('message',e=>{const m=JSON.parse(e.data);if(m.id){const p=requests.get(m.id);requests.delete(m.id);if(m.error)p.reject(Error(m.error.message));else p.resolve(m.result);}else for(const fn of listeners)fn({tabId:1},m.method,m.params)});
await new Promise((resolve,reject)=>{ws.addEventListener('open',resolve,{once:true});ws.addEventListener('error',reject,{once:true})});
const send=(target,method,params)=>new Promise((resolve,reject)=>{const id=++seq;requests.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});
const api={sendCommand:send,onEvent:{addListener:fn=>listeners.add(fn),removeListener:fn=>listeners.delete(fn)},onDetach:{addListener(){},removeListener(){}}};
try {
 await send({},'Page.enable',{});
 const capture=createBackgroundCapture(api);
 let previous='';
 for(const color of ['red','green']) {
  await send({},'Runtime.evaluate',{expression:`document.body.innerHTML='<h1>FRESH ${color}</h1>';document.body.style.background='${color}'`});
  const frame=await capture(1), bytes=Buffer.from(frame.data,'base64');
  assert.equal(bytes.subarray(0,8).toString('hex'),'89504e470d0a1a0a');
  assert.ok(bytes.length>1000);assert.notEqual(frame.data,previous);previous=frame.data;
 }
 assert.equal(listeners.size,0);
} finally { ws.close(); }
'''.replace('__MODULE__', module)
    result = subprocess.run(['node', '--input-type=module', '-e', script, target['webSocketDebuggerUrl']], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


def test_chrome_delivers_tap_timed_hold_and_key_edges_to_an_inactive_tab(cdp_browser, monkeypatch):
    from itertools import count

    from websockets.sync.client import connect

    from web_search_neo import browser_tools
    from web_search_neo.chrome_bridge import ChromeBridgeDriver

    record_keys = """
        window.keyEvents = [];
        for (const type of ["keydown", "keyup"]) {
          window.addEventListener(type, event => {
            keyEvents.push([event.type, event.code, event.isTrusted, performance.now()]);
          });
        }
    """
    cdp_browser.get("about:blank")
    cdp_browser.execute_script(record_keys)
    target_id = cdp_browser.execute_cdp_cmd(
        "Target.createTarget", {"url": "about:blank", "background": True}
    )["targetId"]
    target = next(row for row in _cdp_targets(cdp_browser) if row["id"] == target_id)
    tab_id = 71
    session_id = "inactive-keys"
    ids = count(1)

    with connect(target["webSocketDebuggerUrl"]) as socket:
        def cdp(method, params):
            request_id = next(ids)
            socket.send(json.dumps({"id": request_id, "method": method, "params": params}))
            while True:
                reply = json.loads(socket.recv(timeout=5))
                if reply.get("id") == request_id:
                    assert "error" not in reply, reply
                    return reply.get("result")

        def evaluate(expression):
            return cdp("Runtime.evaluate", {"expression": expression, "returnByValue": True})["result"].get("value")

        class TabBridge:
            def request(self, method, params, timeout=None):
                assert params["tabId"] == tab_id
                if method == "tabs.get":
                    return {"id": tab_id, "status": "complete"}
                if method == "debugger.attach":
                    return cdp("Emulation.setFocusEmulationEnabled", {"enabled": True})
                if method == "events.subscribe":
                    return {}
                assert method == "cdp.send", method
                assert params["method"] == "Input.dispatchKeyEvent", params
                return cdp(params["method"], params["params"])

        assert evaluate("document.visibilityState") == "hidden"
        evaluate("document.body.innerHTML = '<canvas tabindex=0></canvas>'; " + record_keys)
        bridge_driver = ChromeBridgeDriver(TabBridge(), tab_id=tab_id)
        evaluate("document.querySelector('canvas').focus()")
        monkeypatch.setitem(browser_tools._sessions, session_id, browser_tools.BrowserSession(
            driver=bridge_driver, headless=True, profile_mode="current",
        ))
        try:
            def keys(key_names, action="tap", hold_seconds=0):
                return browser_tools.press_keys(key_names, session_id, action=action,
                                                hold_seconds=hold_seconds, include_summary=False)

            keys(["A"])
            keys(["D"], hold_seconds=0.15)
            assert keys(["W", "S"], action="hold")["held_keys"] == ["S", "W"]
            pressed = evaluate("keyEvents")
            assert keys(["W"], action="release")["held_keys"] == ["S"]
            assert keys(["S"], action="release")["held_keys"] == []
            events = evaluate("keyEvents")
        finally:
            browser_tools._sessions.pop(session_id, None)

        assert [row[:3] for row in pressed] == [
            ["keydown", "KeyA", True], ["keyup", "KeyA", True],
            ["keydown", "KeyD", True], ["keyup", "KeyD", True],
            ["keydown", "KeyW", True], ["keydown", "KeyS", True],
        ]
        assert [row[:3] for row in events[len(pressed):]] == [
            ["keyup", "KeyW", True], ["keyup", "KeyS", True],
        ]
        assert events[3][3] - events[2][3] >= 120
        cdp("Emulation.setFocusEmulationEnabled", {"enabled": False})
        assert evaluate("document.visibilityState") == "hidden"

    assert cdp_browser.execute_script("return [document.visibilityState, keyEvents]") == ["visible", []]
