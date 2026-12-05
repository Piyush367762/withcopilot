"""Thin async wrapper around an MCP client session (stdio subprocess or streamable HTTP)."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import AsyncExitStack

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import streamablehttp_client

from observability.tracing import tracer


class ToolError(RuntimeError):
    pass


class Toolbox:
    def __init__(self, url: str | None = None, api_key: str | None = None):
        self.url = url or os.getenv("MCP_SERVER_URL")
        self.api_key = api_key or os.getenv("MCP_API_KEY")
        self._stack = AsyncExitStack()
        self.session: ClientSession | None = None
        self.calls: list[str] = []

    async def __aenter__(self):
        if self.url:
            headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
            r, w, _ = await self._stack.enter_async_context(streamablehttp_client(self.url, headers=headers))
        else:
            params = StdioServerParameters(command=sys.executable, args=["-m", "mcp_server.server"],
                                           env={**os.environ})
            r, w = await self._stack.enter_async_context(stdio_client(params))
        self.session = await self._stack.enter_async_context(ClientSession(r, w))
        await self.session.initialize()
        return self

    async def __aexit__(self, *exc):
        await self._stack.aclose()

    async def list_tools(self) -> list[dict]:
        res = await self.session.list_tools()
        return [{"name": t.name, "description": t.description, "schema": t.inputSchema} for t in res.tools]

    async def call(self, name: str, args: dict, retries: int = 5) -> dict:
        """Call a tool; transparently back off and retry when the server rate-limits us."""
        self.calls.append(name)
        with tracer().start_as_current_span(f"tool.{name}") as span:
            span.set_attribute("tool.name", name)
            span.set_attribute("tool.args", json.dumps(args)[:500])
            for attempt in range(retries + 1):
                res = await self.session.call_tool(name, args)
                text = res.content[0].text if res.content else ""
                if res.isError and "rate_limited" in text and attempt < retries:
                    span.add_event("rate_limited_retry", {"attempt": attempt})
                    await asyncio.sleep(0.1 * 2 ** attempt)
                    continue
                break
            span.set_attribute("tool.error", bool(res.isError))
            if res.isError:
                raise ToolError(text)
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"text": text}
