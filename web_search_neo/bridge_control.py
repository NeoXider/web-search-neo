"""Authenticated bridge control request routing and pending response lifecycle."""

from __future__ import annotations

from collections.abc import Callable
import json
import logging
import os
import threading
from typing import Any
import uuid


def answer_control(daemon: Any, client: Any, message: dict[str, Any], *,
                   browser_run_key: str, logger: logging.Logger) -> None:
    """Route a control message from an already authenticated local client."""
    method = message.get("method")
    if method == "status":
        client.send_quietly(
            {"type": "control_result", "id": message.get("id"), "result": daemon.status()}
        )
        return
    if method == "launch_default_profile":
        # This control path is available only after the local client handshake.
        # Never accept executable paths or flags, even from an authenticated peer.
        response = {"type": "control_result", "id": message.get("id")}
        try:
            if set(message) != {"type", "id", "method", "window_mode", "wait_seconds"}:
                raise ValueError("Invalid Chrome startup control fields")
            headers = getattr(getattr(client.connection, "request", None), "headers", None)
            if headers is None or "Origin" in headers:
                raise ValueError("Chrome startup requires an authenticated local non-browser client")
            from web_search_neo.chrome_availability import broker_default_profile
            launched = broker_default_profile(message["window_mode"], message["wait_seconds"],
                                              lambda: daemon.status()["connected"])
            response["result"] = {"launched": launched}
        except (OSError, ValueError, TimeoutError) as exc:
            response["error"] = str(exc)
        client.send_quietly(response)
        return
    if method == "claim_tab":
        client.send_quietly(
            {
                "type": "control_result",
                "id": message.get("id"),
                "result": daemon._claim_tab(
                    client, message.get("tab_id"), message.get(browser_run_key)
                ),
            }
        )
        return
    if method == "release_tab":
        client.send_quietly(
            {
                "type": "control_result",
                "id": message.get("id"),
                "result": daemon._release_tab(client, message.get("tab_id")),
            }
        )
        return
    if method == "shutdown":
        reason = str(message.get("reason") or "no reason given")
        logger.info("Bridge client %s asked the daemon to exit: %s", client.label, reason)
        client.send_quietly(
            {
                "type": "control_result",
                "id": message.get("id"),
                "result": {"stopping": True, "version": daemon.version, "pid": os.getpid()},
            }
        )
        # Stopping the server closes this very socket, so it cannot run on
        # the thread that still has to return from this handler.
        threading.Thread(
            target=daemon.shutdown, name="web-search-neo-bridge-stop", daemon=True
        ).start()
        return
    client.send_quietly(
        {
            "type": "control_result",
            "id": message.get("id"),
            "error": f"Unknown bridge control method {method!r}",
        }
    )


def request_control(
    bridge: Any, method: str, fields: dict[str, Any] | None, timeout: float, *, start: bool,
    pending_factory: Callable[..., Any], error_type: type[RuntimeError],
) -> Any:
    """Ask the daemon something about itself, rather than asking the browser."""
    if start:
        bridge.start()
    with bridge._state_lock:
        connection = bridge._daemon
        if connection is None:
            raise error_type(
                f"No bridge daemon is linked, so '{method}' could not be asked"
            )
        request_id = uuid.uuid4().hex
        pending = pending_factory(event=threading.Event(), connection=connection)
        bridge._pending[request_id] = pending
    try:
        payload = json.dumps(
            {"type": "control", "id": request_id, "method": method, **(fields or {})}
        )
        try:
            with bridge._send_lock:
                connection.send(payload)
        except Exception as exc:
            raise error_type(
                f"The bridge daemon link dropped while asking '{method}': {exc}"
            ) from exc
        if not pending.event.wait(max(0.1, timeout)):
            raise TimeoutError(f"The bridge daemon did not answer '{method}'")
        if pending.error:
            raise error_type(str(pending.error))
        return pending.result
    finally:
        with bridge._state_lock:
            bridge._pending.pop(request_id, None)
