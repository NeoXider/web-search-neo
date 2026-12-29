import subprocess
from pathlib import Path


def test_render_lease_lifecycle_and_capture_arbitration():
    module = (Path(__file__).resolve().parents[1] / 'chrome-extension/background-capture.js').as_uri()
    script = r'''
import assert from 'node:assert/strict';
import {createBackgroundCapture, createBackgroundRenderLease} from '__MODULE__';
function event() {
  const listeners = new Set();
  return {addListener: fn => listeners.add(fn), removeListener: fn => listeners.delete(fn),
    emit: (...args) => [...listeners].forEach(fn => fn(...args)), get count() { return listeners.size; }};
}
const tick = () => new Promise(resolve => setImmediate(resolve));
function fixture(ttl=1000, timeout=100, hook=()=>{}) {
  const calls=[], casts=new Map(); let seq=0;
  const api={onEvent:event(),onDetach:event(),sendCommand:async(target,method,params)=>{
    calls.push({target,method,params});
    await hook(target,method,params,api);
    if(method==='Page.startScreencast') {
      if(casts.has(target.tabId)) throw Error('already active');
      casts.set(target.tabId,params.format);
      api.onEvent.emit(target,'Page.screencastFrame',{sessionId:++seq,data:params.format==='png'?'full-size-png':'discard-me'});
    } else if(method==='Page.stopScreencast') casts.delete(target.tabId);
  }};
  const capture=createBackgroundCapture(api,timeout,timeout);
  const lease=createBackgroundRenderLease(api,capture,ttl,timeout);
  return {api,calls,casts,lease};
}
const f=fixture();
const first=await f.lease.start(7); await tick();
assert.equal(first.active,true);
assert.ok(first.expires_at>Date.now());
assert.deepEqual(f.calls[0].params,{format:'jpeg',quality:1,maxWidth:16,maxHeight:16,everyNthFrame:1});
assert.deepEqual(f.calls[1].params,{sessionId:1});
f.api.onEvent.emit({tabId:8},'Page.screencastFrame',{sessionId:3,data:'wrong tab'});
f.api.onEvent.emit({tabId:7,sessionId:'child'},'Page.screencastFrame',{sessionId:4,data:'wrong session'});
f.api.onEvent.emit({tabId:7},'Page.screencastFrame',{sessionId:5,data:'discard too'});
await tick(); assert.equal(f.calls.length,3); assert.deepEqual(f.calls[2].params,{sessionId:5});
const renewed=await f.lease.start(7); assert.ok(renewed.expires_at>=first.expires_at);
assert.equal(f.calls.filter(x=>x.method==='Page.startScreencast').length,1);
assert.deepEqual(await f.lease.takeScreenshot(7),{data:'full-size-png'}); await tick();
assert.equal(f.casts.get(7),'jpeg'); assert.deepEqual(f.lease.status(7),renewed);
assert.deepEqual(f.calls.filter(x=>x.method==='Page.startScreencast').map(x=>x.params.format),['jpeg','png','jpeg']);
assert.deepEqual(await f.lease.stop(7),{active:false}); assert.equal(f.casts.size,0); assert.equal(f.api.onEvent.count,0);
assert.deepEqual(await f.lease.stop(7),{active:false});
const expired=fixture(20); await expired.lease.start(1); await new Promise(r=>setTimeout(r,45));
assert.deepEqual(expired.lease.status(1),{active:false}); assert.equal(expired.casts.size,0);
const external=fixture(1000,100,(t,m,p,api)=>{if(m==='Page.startScreencast')api.onEvent.emit(t,'Page.screencastFrame',{sessionId:42,data:'external'});}); external.casts.set(1,'external');
await assert.rejects(external.lease.start(1),/already active/);
assert.deepEqual(external.calls.map(x=>x.method),['Page.startScreencast']);
assert.equal(external.casts.get(1),'external'); assert.equal(external.api.onEvent.count,0);
let failAck;
const stale=fixture(1000,100,(target,method)=>method==='Page.screencastFrameAck'&&!failAck?new Promise((_,reject)=>failAck=reject):undefined);
await stale.lease.start(1); await tick(); await stale.lease.stop(1); await stale.lease.start(1); failAck(Error('old ack'));
await tick(); assert.equal(stale.lease.status(1).active,true); await stale.lease.stop(1);
let failBorrowedAck;
const borrowed=fixture(1000,100,(t,m)=>m==='Page.screencastFrameAck'&&!failBorrowedAck?new Promise((_,reject)=>failBorrowedAck=reject):undefined);
await borrowed.lease.start(1); await tick(); await borrowed.lease.takeScreenshot(1); await tick();
failBorrowedAck(Error('previous cast ack')); await tick();
assert.equal(borrowed.lease.status(1).active,true); await borrowed.lease.stop(1);
let stopCount=0;
const retry=fixture(1000,100,(t,m)=>{if(m==='Page.stopScreencast'&&++stopCount===1)throw Error('transient stop failure');});
await retry.lease.start(1); await retry.lease.stop(1); assert.equal(stopCount,2); assert.equal(retry.casts.size,0);
const broken=fixture(1000,100,(t,m)=>{if(m==='Page.screencastFrameAck') throw Error('ack failed');});
await broken.lease.start(2).catch(()=>{}); await tick();
assert.equal(broken.lease.status(2).active,false); assert.equal(broken.casts.size,0);
const detach=fixture(); await detach.lease.start(2); detach.lease.detached(2); detach.casts.delete(2);
assert.equal(detach.lease.status(2).active,false); assert.equal(detach.api.onEvent.count,0);
assert.equal(detach.calls.filter(x=>x.method==='Page.stopScreencast').length,0);
let finish;
const late=fixture(1000,20,(t,m)=>m==='Page.startScreencast'?new Promise(r=>finish=r):undefined);
await assert.rejects(late.lease.start(3),/timed out/);
await assert.rejects(late.lease.start(3),/stopping/); finish(); await tick();
assert.equal(late.casts.size,0); assert.equal(late.api.onEvent.count,0);
const all=fixture(); await all.lease.start(3); await all.lease.start(4); await all.lease.stopAll();
assert.equal(all.casts.size,0); assert.equal(all.api.onEvent.count,0);
'''.replace('__MODULE__', module)
    result = subprocess.run(['node', '--input-type=module', '-e', script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_render_lease_dispatch_requires_daemon_verified_claim():
    from test_chrome_bridge import _node_worker_eval, _WORKER_READY, _TAB_WORLD, _VERIFIED_SOCKET

    outcome = _node_worker_eval(_WORKER_READY + _TAB_WORLD + _VERIFIED_SOCKET + """
      const socket = await openSocket();
      chrome.debugger.onEvent.removeListener = () => {};
      const calls = [];
      chrome.debugger.sendCommand = async (target, method) => {
        calls.push(method);
        return {};
      };
      let seq = 0;
      const send = async (method, agent) => {
        const id = 'lease-' + ++seq;
        await worker.handleCommand(socket, {type:'command', id, method, params:{tabId:7}, agent});
        return socket.sent.map(item => JSON.parse(item)).find(item => item.id === id);
      };
      await send('debugger.attach');
      const rejected = [];
      for (const agent of [undefined, {label:'agent#42',claim_holder:null},
                           {label:'agent#42',claim_holder:'agent#99'}, {label:'',claim_holder:''}]) {
        for (const method of ['renderLease.start','renderLease.status','renderLease.stop']) {
          rejected.push(await send(method, agent));
        }
      }
      const valid = {label:'agent#42',claim_holder:'agent#42'};
      const start = await send('renderLease.start',valid);
      const status = await send('renderLease.status',valid);
      const stop = await send('renderLease.stop',valid);
      return {rejected,start,status,stop,calls};
    """)
    assert len(outcome['rejected']) == 12
    assert all('own the tab claim' in row['error'] for row in outcome['rejected'])
    assert outcome['start']['result']['active'] is True
    assert outcome['status']['result'] == outcome['start']['result']
    assert outcome['stop']['result'] == {'active': False}, outcome['stop']
    assert outcome['calls'].count('Page.startScreencast') == 1
    assert outcome['calls'].count('Page.stopScreencast') == 1
