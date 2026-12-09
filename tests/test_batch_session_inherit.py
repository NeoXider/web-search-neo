"""Steps without session_id reuse the batch's last explicit session_id (09.12.2026).

Agents wrote [open session "s", run_script, close] and the last two steps landed on
"default": "Browser session 'default' does not exist".
"""

from __future__ import annotations

import asyncio

from web_search_neo import dispatch, main


def _run(actions, monkeypatch):
    seen: list[tuple[str, str | None]] = []

    async def fake_run_one(facade, index, spec, action_name, arguments, summary):
        seen.append((action_name, arguments.get("session_id")))
        return {"index": index, "action": action_name, "success": True, "data": {}}

    monkeypatch.setattr(dispatch, "_run_one", fake_run_one)
    asyncio.run(main._execute_actions(actions))
    return seen


def test_later_steps_inherit_the_explicit_session(monkeypatch) -> None:
    seen = _run([
        {"action": "open", "url": "https://example.com", "session_id": "s"},
        {"action": "run_script", "script": "return 1"},
        {"action": "close"},
    ], monkeypatch)
    assert seen == [("open", "s"), ("run_script", "s"), ("close", "s")]


def test_a_batch_without_any_session_keeps_the_default(monkeypatch) -> None:
    seen = _run([{"action": "run_script", "script": "return 1"}], monkeypatch)
    assert seen == [("run_script", None)]


def test_a_new_explicit_session_takes_over(monkeypatch) -> None:
    seen = _run([
        {"action": "open", "url": "https://example.com", "session_id": "a"},
        {"action": "open", "url": "https://example.com", "session_id": "b"},
        {"action": "close"},
    ], monkeypatch)
    assert seen[-1] == ("close", "b")


def test_steps_without_a_session_field_are_untouched(monkeypatch) -> None:
    seen = _run([
        {"action": "open", "url": "https://example.com", "session_id": "s"},
        {"action": "search", "query": "x"},
    ], monkeypatch)
    assert seen[-1] == ("search", None)
