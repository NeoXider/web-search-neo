"""Tab-local look and input isolation without a real desktop or Chrome process."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from web_search_neo import browser_tools, extra_actions


class TabDriver:
    is_extension_bridge = True

    def __init__(self, locked=False):
        self.locked = locked
        self.log = []
        self.switch_to = SimpleNamespace(default_content=lambda: None)
        self.skip_lock_after = None

    def execute_script(self, script, *args):
        if 'planned look point' in script:
            if self.locked:
                return {"ok": False, "locked": True, "error": "locked"}
            points = args[1]
            ok = args[0] == '#pad' and all(20 <= x < 720 and 80 <= y < 480 for x, y in points)
            return {"ok": ok, "locked": False, "width": 1000, "height": 700,
                    "error": None if ok else "outside canvas"}
        if 'const locked = document.pointerLockElement' in script:
            return {"locked": self.locked, "element": 'pad' if self.locked else None}
        raise AssertionError(f"Unexpected page script: {script[:80]}")

    def execute_cdp_cmd(self, command, params):
        self.log.append((command, dict(params)))
        if self.skip_lock_after and len(self.log) >= self.skip_lock_after:
            self.locked = False
        return {}


@pytest.fixture
def tabs(monkeypatch):
    a, b, active = TabDriver(), TabDriver(), TabDriver()
    sessions = {name: browser_tools.BrowserSession(driver=driver, headless=False, profile_mode='current')
                for name, driver in [('a', a), ('b', b)]}
    for session in sessions.values():
        session.pointer_x, session.pointer_y = 300, 200
    monkeypatch.setattr(browser_tools, '_get_session', sessions.__getitem__)
    monkeypatch.setattr(browser_tools, '_select_frame', lambda *_: None)
    monkeypatch.setattr(browser_tools, '_focus_target', lambda *_: None)
    monkeypatch.setattr(browser_tools, '_page_summary', lambda _driver, session_id: {'session_id': session_id})
    mapping = browser_tools._FrameMap(page_width=1000, page_height=700)
    monkeypatch.setattr(browser_tools, '_pointer_context', lambda *_: (mapping, {'width': 1000, 'height': 700}))
    monkeypatch.setattr(browser_tools, '_perform_key_events',
                        lambda driver, events: driver.log.extend(('key', dict(event)) for event in events))
    return sessions, a, b, active


def test_unlocked_normal_look_refuses_without_any_input(tabs):
    _, a, b, active = tabs
    result = asyncio.run(extra_actions.browser_look(20, 15, session_id='a'))
    assert result['success'] is False and result['reason'] == 'pointer_lock_missing'
    assert result['moved_x'] == result['moved_y'] == 0
    assert a.log == b.log == active.log == []


def test_current_profile_never_requests_or_releases_native_lock(tabs):
    _, a, b, active = tabs
    assert browser_tools.pointer_lock('acquire', 'a')['success'] is False
    assert browser_tools.pointer_lock('release', 'a')['success'] is True
    a.locked = True
    assert browser_tools.pointer_lock('status', 'a')['locked'] is True
    assert browser_tools.pointer_lock('release', 'a')['success'] is False
    assert a.locked and a.log == b.log == active.log == []


def test_locked_look_stops_after_lock_is_lost(tabs):
    _, a, _, _ = tabs
    a.locked = True
    a.skip_lock_after = 1
    result = asyncio.run(extra_actions.browser_look(20, 10, session_id='a', steps=2, duration_ms=0))
    assert result['success'] is False and result['reason'] == 'pointer_lock_lost'
    assert (result['moved_x'], result['moved_y']) == (10, 5)
    assert len(a.log) == 1


def test_canvas_preflights_whole_path_and_invalid_mode(tabs):
    _, a, b, active = tabs
    with pytest.raises(ValueError, match='look mode'):
        asyncio.run(extra_actions.browser_look(20, 10, session_id='a', mode='wrong'))
    result = asyncio.run(extra_actions.browser_look(1000, 0, session_id='a', mode='canvas', selector='#pad'))
    assert result['success'] is False and result['reason'] == 'canvas_path_blocked'
    assert a.log == b.log == active.log == []
    a.locked = True
    result = asyncio.run(extra_actions.browser_look(20, 10, session_id='a', mode='canvas', selector='#pad'))
    assert result['success'] is False and result['reason'] == 'canvas_mode_requires_unlocked_pointer'
    assert a.log == []


def test_overlapping_tab_holds_look_and_cleanup_are_independent(tabs):
    sessions, a, b, active = tabs
    def hold(name, key, button):
        return browser_tools.input_batch(key_actions=[{'key': key, 'action': 'hold'}],
            pointer_actions=[{'action': 'press', 'x': 300, 'y': 200, 'button': button}],
            session_id=name, include_summary=False)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(hold, 'a', 'W', 'left')
        second = pool.submit(hold, 'b', 'D', 'right')
        assert first.result()['held_keys'] == ['W']
        assert second.result()['held_keys'] == ['D']
    async def move_both():
        return await asyncio.gather(extra_actions.browser_look(21, -2, 'a', steps=2, duration_ms=0,
                                     mode='canvas', selector='#pad'),
                                    extra_actions.browser_look(-20, 5, 'b', steps=2, duration_ms=0,
                                     mode='canvas', selector='#pad'))
    ra, rb = asyncio.run(move_both())
    assert ra['success'] and rb['success'] and not ra['game_turn_verified'] and not rb['game_turn_verified']
    assert (sessions['a'].pointer_x, sessions['a'].pointer_y) == (321, 198)
    assert (sessions['b'].pointer_x, sessions['b'].pointer_y) == (280, 205)
    before = list(b.log)
    browser_tools.release_inputs('a')
    assert b.log == before and sessions['b'].held_buttons == {'right'} and list(sessions['b'].held_keys) == ['D']
    result = asyncio.run(extra_actions.browser_look(7, 4, 'b', steps=1, duration_ms=0, mode='canvas', selector='#pad'))
    assert result['success'] and b.log[-1][1]['buttons'] == 2
    browser_tools.release_inputs('b')
    assert not sessions['a'].held_keys and not sessions['a'].held_buttons
    assert not sessions['b'].held_keys and not sessions['b'].held_buttons
    assert active.log == []
