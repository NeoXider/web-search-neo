"""The one place web-search-neo touches FastMCP internals.

FastMCP exposes no public accessor for a registered tool's generated argument
model or JSON schema, which action validation and ``action_schema`` both need.
Every such read goes through :func:`tool_registry`, so an ``mcp`` release that
reshapes those internals fails here with an explicit message instead of as a
scattered ``AttributeError``.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

from mcp.server.fastmcp import FastMCP, Image
from mcp.types import CallToolResult, TextContent

from web_search_neo.contract.action_schema import action_envelope
from web_search_neo.bridge_attach import attach_progress
from web_search_neo.msp_date_time import stamp_now


def info_result(value: Any, *, stamp: bool = True) -> Any:
    """Return screenshot content blocks directly and stamp ordinary JSON results."""
    if isinstance(value, list) and len(value) == 2 and isinstance(value[0], Image) and isinstance(value[1], str):
        image, text = value
        return CallToolResult(content=[image.to_image_content(), TextContent(type="text", text=text)])
    return stamp_now(value) if stamp else value


def _mcp_version() -> str:
    try:
        from importlib.metadata import version

        return version("mcp")
    except Exception:
        return "unknown"


def set_server_version(version: str, *servers: FastMCP) -> None:
    """Use the low-level Server's version in MCP initialization metadata.

    FastMCP does not accept a version argument on supported SDK releases;
    otherwise the low-level Server reports the installed MCP SDK version.
    """
    for server in servers:
        low_level = getattr(server, "_mcp_server", None)
        if low_level is None or not hasattr(low_level, "version"):
            raise RuntimeError(f"installed mcp {_mcp_version()} does not expose a low-level server version")
        low_level.version = version

def tool_registry(server: FastMCP) -> dict[str, Any]:
    """FastMCP's name -> Tool map (``server._tool_manager._tools``)."""
    manager = getattr(server, "_tool_manager", None)
    tools = getattr(manager, "_tools", None)
    if not isinstance(tools, dict):
        raise RuntimeError(
            "web-search-neo needs FastMCP._tool_manager._tools, which the installed "
            f"mcp {_mcp_version()} no longer provides; update "
            "web_search_neo/mcp_compat.py for this mcp release or pin mcp<the new version"
        )
    return tools


def registered_tool(server: FastMCP, name: str) -> Any:
    """One registered FastMCP Tool; KeyError when ``name`` is not registered."""
    tools = tool_registry(server)
    if name not in tools:
        raise KeyError(name)
    return tools[name]


def publish_action_envelope(server: FastMCP, legacy: FastMCP, actions: dict[str, Any],
                            aliases: tuple[str, ...]) -> None:
    """Enrich published metadata while retaining permissive runtime validation.

    A missing action must reach our actionable batch error, and alias-only calls
    remain accepted. Changing the argument model would reject both too early.
    """
    envelope = action_envelope(
        ((name, registered_tool(legacy, spec.tool_name).parameters) for name, spec in actions.items()), aliases,
    )
    parameters = registered_tool(server, "web_action").parameters
    parameters["properties"]["actions"]["items"] = envelope
    # A $ref is rooted in the complete tool schema, not in actions.items.
    definitions = envelope.pop("$defs", None)
    if definitions:
        parameters.setdefault("$defs", {}).update(definitions)


def _payload_of(result: Any) -> Any:
    """The structured value FastMCP produced for a tool call, if any."""
    if isinstance(result, tuple) and len(result) == 2:
        structured = result[1]
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured
    if isinstance(result, dict):
        return result
    if isinstance(result, (list, tuple)) and len(result) == 1:
        block = result[0]
        if isinstance(block, TextContent):
            try:
                return json.loads(block.text)
            except ValueError:
                return None
    return None


_active_calls = 0
_active_calls_lock = threading.Lock()


def active_tool_calls() -> int:
    with _active_calls_lock:
        return _active_calls


def _enter_tool_call() -> None:
    global _active_calls
    with _active_calls_lock:
        _active_calls += 1


def _leave_tool_call() -> None:
    global _active_calls
    with _active_calls_lock:
        _active_calls = max(0, _active_calls - 1)


class ReportingFastMCP(FastMCP):
    """FastMCP that marks soft failures of selected tools with ``isError=true``.

    ``web_action`` answers a failed step with ``{"success": false, ...}``
    rather than raising, so a batch can report what ran. Over MCP that payload
    is still returned in full, but flagged as an error, matching how
    ``web_info`` failures (which raise) reach the client.
    """

    soft_failure_tools: frozenset[str] = frozenset({"web_action"})

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        _enter_tool_call()
        try:
            return await self._call_tool(name, arguments)
        finally:
            _leave_tool_call()

    def _progress_reporter(self):
        context = self.get_context()
        try:
            meta = context.request_context.meta
        except ValueError:
            return None
        if meta is None or meta.progressToken is None:
            return None
        loop, started = asyncio.get_running_loop(), time.monotonic()

        def report(message: str) -> None:
            if not loop.is_closed():
                asyncio.run_coroutine_threadsafe(
                    context.report_progress(time.monotonic() - started, message=message), loop
                )

        return report

    async def _call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        token = attach_progress.set(self._progress_reporter())
        try:
            result = await super().call_tool(name, arguments)
        finally:
            attach_progress.reset(token)
        if name not in self.soft_failure_tools:
            return result
        payload = _payload_of(result)
        if not (isinstance(payload, dict) and payload.get("success") is False):
            return result
        if isinstance(result, tuple) and len(result) == 2:
            content = list(result[0])
        else:
            content = [TextContent(type="text", text=json.dumps(payload, indent=2))]
        return CallToolResult(
            content=content,
            structuredContent=result[1] if isinstance(result, tuple) else None,
            isError=True,
        )
