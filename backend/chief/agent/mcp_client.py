"""MCP client used by the agent when CHIEF_TOOLS=mcp.

One long-lived stdio session to `chief mcp` runs on a background event loop, so each tool call costs a
local round trip instead of a process start. Every call goes through the 'mcp' circuit breaker; if the
server is down or slow, the agent falls back to the same tools in-process (see Toolkit.call).
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path

from . import resilience as rz

BACKEND = Path(__file__).resolve().parents[2]


class MCPBridge:
    def __init__(self, folder: str | Path, start_timeout: float = 30.0):
        self.folder = str(Path(folder).resolve())
        self.loop: asyncio.AbstractEventLoop | None = None
        self.session = None
        self.error: str | None = None
        self._ready = threading.Event()
        self._stop: asyncio.Event | None = None
        self._lock = threading.Lock()
        self.start_timeout = start_timeout
        self._start()

    def _start(self):
        self._ready.clear()
        self.error = None
        threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True, name="mcp-bridge").start()
        if not self._ready.wait(self.start_timeout):
            self.error = self.error or "MCP server did not start in time"

    async def _main(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(command=sys.executable, args=["-m", "chief.cli", "mcp", "--data", self.folder],
                                       cwd=str(BACKEND), env=dict(os.environ))  # pass CHIEF_* settings through
        try:
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    self.session, self.loop = session, asyncio.get_running_loop()
                    self._stop = asyncio.Event()
                    self._ready.set()
                    await self._stop.wait()
        except BaseException as err:  # noqa: BLE001
            self.error = f"MCP session ended: {str(err)[:160]}"
        finally:
            self.session = None
            self._ready.set()

    @property
    def up(self) -> bool:
        return self.session is not None and self.loop is not None

    def tools(self) -> list[str]:
        res = asyncio.run_coroutine_threadsafe(self.session.list_tools(), self.loop).result(10)
        return [t.name for t in res.tools]

    def call(self, name: str, args: dict, timeout: float = 20.0) -> dict:
        def run():
            with self._lock:
                if not self.up:
                    self._start()  # self-heal: restart a dead session
                if not self.up:
                    raise ConnectionError(self.error or "MCP server unavailable")
            fut = asyncio.run_coroutine_threadsafe(self.session.call_tool(name, args), self.loop)
            res = fut.result(timeout)
            if getattr(res, "is_error", False) or getattr(res, "isError", False):
                text = " ".join(getattr(c, "text", "") for c in res.content)
                raise PermissionError(text[:200])
            data = getattr(res, "structured_content", None) or getattr(res, "structuredContent", None)
            if data is None:
                data = json.loads(res.content[0].text)
            return data.get("result", data) if isinstance(data, dict) and set(data) == {"result"} else data
        out, _ = rz.call("mcp", run, attempts=2, base=0.2)
        return out

    def close(self):
        if self.loop and self._stop:
            self.loop.call_soon_threadsafe(self._stop.set)
