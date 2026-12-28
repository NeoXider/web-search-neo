"""Use the registered MCP tools directly in a long-lived CLI daemon."""
from __future__ import annotations

import asyncio
import threading

from mcp.types import CallToolResult

from web_search_neo import main


class LocalClient:
    """Keep a single event loop alive across calls, including background macros."""

    def __init__(self) -> None:
        main.plugins.load_plugins()
        main.publish_action_envelope(main.mcp, main.legacy_mcp, main._ACTIONS, main._ACTION_KEY_ALIASES)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, name="wsn-tools", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self.loop)
            for task in pending:
                task.cancel()
            if pending:
                self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            self.loop.run_until_complete(self.loop.shutdown_default_executor())
            self.loop.close()

    def call(self, tool: str, args: dict) -> dict:
        try:
            result = asyncio.run_coroutine_threadsafe(main.mcp.call_tool(tool, args), self.loop).result()
        except Exception as exc:
            return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        if isinstance(result, CallToolResult):
            return result.model_dump(mode="json", by_alias=True, exclude_none=True)
        content = result[0] if isinstance(result, tuple) else result
        return {"isError": False, "content": [
            item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in content
        ]}

    def busy(self) -> bool:
        return not main.auto_update._worker_idle()

    def close(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=10)
