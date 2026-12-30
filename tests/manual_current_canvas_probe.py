"""Explicitly opt-in, live current-Chrome two-tab CDP regression.

No focus/activation, no native/virtual pointer lock, no OS input, no live site.
Run with the existing compatible companion and --confirm-current-chrome.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import threading
import uuid

os.environ['WEB_SEARCH_NEO_AUTO_UPDATE'] = '0'
os.environ['WEB_SEARCH_NEO_BRIDGE_AUTOSPAWN'] = '0'
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from web_search_neo import browser_tools, main
from web_search_neo.chrome_bridge import list_current_chrome_tabs


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != '/':
            self.send_error(404)
            return
        data = (ROOT / 'tests/fixtures/games/canvas_scope.html').read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args):
        pass


def tabs_metadata():
    status = list_current_chrome_tabs(1.0)
    assert status['connected'], 'Existing current Chrome companion is not connected'
    rows = {row['id']: bool(row.get('active')) for row in status['tabs']}
    return rows


async def action(*actions, expected=True):
    result = await main.web_action(list(actions))
    assert result['success'] is expected, result
    return result


async def snapshot(session_id):
    return await asyncio.to_thread(browser_tools.execute_js, 'return window.fixtureSnapshot();', session_id=session_id)


async def run(url):
    suffix = uuid.uuid4().hex[:10]
    a, b = f'canvas-a-{suffix}', f'canvas-b-{suffix}'
    own_ids = [a, b]
    receipts = {}
    active_before = None
    tab_ids = []
    try:
        active_before = {tid for tid, active in tabs_metadata().items() if active}
        assert active_before, 'No existing active control tab'
        opened = await action(*[{'action':'open','session_id':sid,'url':url,'profile_mode':'current',
            'window_mode':'normal','headless':False,'auto_launch':False,'persist':False,'agent_label':'Canvas isolation QA'} for sid in own_ids])
        tab_ids = [r['data']['current_tab_id'] for r in opened['results']]
        rows = tabs_metadata()
        assert all(rows.get(tid) is False for tid in tab_ids), 'Both controlled tabs must stay inactive'
        assert {tid for tid, active in rows.items() if active} == active_before
        for sid in own_ids:
            state = (await snapshot(sid))['value']
            assert not state['locked'] and not state['virtual'] and state['events']==[]
        refused = await action({'action':'pointer_lock','operation':'acquire','session_id':a},expected=False)
        receipts['acquire_refused'] = refused['results'][0]['data']
        assert receipts['acquire_refused']['reason']=='current_profile_native_lock_untouched'
        failed = await action({'action':'look','session_id':a,'dx':10,'dy':5}, expected=False)
        receipts['locked_look_refused'] = failed['results'][0]['data']
        assert receipts['locked_look_refused']['reason']=='pointer_lock_missing'
        assert (await snapshot(a))['value']['events']==[]
        async def hold(sid, key, button, x, y):
            return await action({'action':'pointer','session_id':sid,'pointer_action':'move','x':x,'y':y,'include_summary':False},
                {'action':'input','session_id':sid,'key_actions':[{'key':key,'action':'hold'}],
                 'pointer_actions':[{'action':'press','button':button,'x':x,'y':y}],'include_summary':False})
        await asyncio.gather(hold(a,'W','left',320,250),hold(b,'D','right',440,270))
        async def look(sid, dx, dy):
            result = await action({'action':'look','session_id':sid,'mode':'canvas','selector':'#pad','dx':dx,'dy':dy,'steps':8,'duration_ms':160})
            data = result['results'][0]['data']
            assert data['pointer_locked'] is False and data['game_turn_verified'] is False
            return data
        receipts['look_results'] = await asyncio.gather(look(a,24,-16),look(b,-32,16))
        held = [(await snapshot(sid))['value'] for sid in own_ids]
        receipts['held'] = held
        for state, key, code, button, buttons, dx, dy in [(held[0],'w','KeyW',0,1,24,-16),(held[1],'d','KeyD',2,2,-32,16)]:
            events = state['events']
            assert Counter(e['type'] for e in events) == Counter({'pointermove':10,'mousemove':10,'pointerdown':1,'keydown':1})
            assert [(e['key'],e['code']) for e in events if e['type']=='keydown']==[(key,code)]
            assert [(e['button'],e['buttons']) for e in events if e['type']=='pointerdown']==[(button,buttons)]
            moves = [e for e in events if e['type']=='pointermove' and e['buttons']==buttons]
            assert len(moves)==8 and all(e['trusted'] and not e['locked'] for e in moves)
            assert (sum(e['dx'] for e in moves),sum(e['dy'] for e in moves))==(dx,dy)
            mouse_moves = [e for e in events if e['type']=='mousemove' and e['buttons']==buttons]
            assert [(e['dx'],e['dy']) for e in mouse_moves] == [(e['dx'],e['dy']) for e in moves]
        refused_bounds = await action({'action':'look','session_id':a,'mode':'canvas','selector':'#pad','dx':1000,'dy':0},expected=False)
        assert refused_bounds['results'][0]['data']['reason']=='canvas_path_blocked'
        assert (await snapshot(a))['value']['events']==held[0]['events']
        await action({'action':'release_inputs','session_id':a})
        after_release_a=(await snapshot(a))['value']['events']
        assert (await snapshot(b))['value']['events']==held[1]['events']
        await action({'action':'look','session_id':b,'mode':'canvas','selector':'#pad','dx':7,'dy':4,'steps':1,'duration_ms':0})
        continued=(await snapshot(b))['value']
        last=[e for e in continued['events'] if e['type']=='pointermove'][-1]
        assert (last['dx'],last['dy'],last['buttons'])==(7,4,2)
        await action({'action':'release_inputs','session_id':b})
        final=[(await snapshot(sid))['value'] for sid in own_ids]
        receipts['final']=final
        assert final[0]['events']==after_release_a
        for state, key, code, button, buttons, move_count, final_click in [(final[0],'w','KeyW',0,1,10,'click'),(final[1],'d','KeyD',2,2,11,'contextmenu')]:
            events=state['events']
            assert Counter(e['type'] for e in events) == Counter({'pointermove':move_count,'mousemove':move_count,
                'pointerdown':1,'pointerup':1,'keydown':1,'keyup':1,final_click:1})
            assert [(e['key'],e['code']) for e in events if e['type']=='keydown']==[(key,code)]
            assert [(e['key'],e['code']) for e in events if e['type']=='keyup']==[(key,code)]
            assert [(e['button'],e['buttons']) for e in events if e['type']=='pointerdown']==[(button,buttons)]
            assert [(e['button'],e['buttons']) for e in events if e['type']=='pointerup']==[(button,0)]
            assert all(e['trusted'] and not e['locked'] for e in events)
            assert not state['virtual'] and not state['locked']
        rows=tabs_metadata()
        assert all(rows.get(tid) is False for tid in tab_ids)
        assert {tid for tid, active in rows.items() if active}==active_before
        receipts['active_third_unchanged']=True
        receipts['success']=True
        return receipts
    finally:
        # Only sessions generated for this run; no close_all and no tab activation.
        for sid in own_ids:
            if sid in browser_tools._sessions:
                await main.web_action([{'action':'release_inputs','session_id':sid}])
                await main.web_action([{'action':'close','session_id':sid}])
        if active_before is not None:
            rows=tabs_metadata()
            assert all(tid not in rows for tid in tab_ids), 'Only own tabs should have been removed'
            assert {tid for tid, active in rows.items() if active}==active_before
            receipts['active_third_unchanged_after_cleanup']=True


def main_cli():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--confirm-current-chrome',action='store_true',required=True)
    args=parser.parse_args()
    with ThreadingHTTPServer(('127.0.0.1',0),FixtureHandler) as server:
        worker=threading.Thread(target=server.serve_forever,daemon=True); worker.start()
        try:
            print(json.dumps(asyncio.run(run(f'http://127.0.0.1:{server.server_port}/')),ensure_ascii=False))
        finally:
            server.shutdown(); worker.join()

if __name__=='__main__':
    main_cli()
