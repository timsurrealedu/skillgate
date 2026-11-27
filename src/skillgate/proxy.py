"""Lazy async downstream MCP connection pool and tool call proxy."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
import os
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client import streamable_http
from mcp.client.stdio import stdio_client

from .config import McpServerSpec
from .index import SkillGateIndex


def _resolve_streamable_http_client():
    return getattr(streamable_http, "streamable_http_client", None) or getattr(
        streamable_http, "streamablehttp_client"
    )


@dataclass
class _WarmSession:
    spec: McpServerSpec
    fingerprint: str
    stack: AsyncExitStack
    session: ClientSession


class McpProxyPool:
    """Connects lazily to downstream MCP servers on first tool listing or call."""

    def __init__(self, index: SkillGateIndex):
        self.index = index
        self._sessions: dict[str, _WarmSession] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def warm_servers(self) -> list[str]:
        return sorted(self._sessions)

    def _lock_for(self, name: str) -> asyncio.Lock:
        lock = self._locks.get(name)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[name] = lock
        return lock

    async def _drop_session(self, name: str) -> None:
        warm = self._sessions.pop(name, None)
        if warm is not None:
            try:
                await warm.stack.aclose()
            except Exception:
                pass

    async def _connect(self, spec: McpServerSpec) -> ClientSession:
        fp = spec.fingerprint()
        existing = self._sessions.get(spec.name)
        if existing is not None:
            if existing.fingerprint == fp:
                return existing.session
            await self._drop_session(spec.name)

        stack = AsyncExitStack()
        try:
            if spec.url:
                http_client_fn = _resolve_streamable_http_client()
                streams = await stack.enter_async_context(http_client_fn(spec.url))
                read_stream, write_stream = streams[0], streams[1]
            else:
                merged_env = dict(os.environ)
                merged_env.update(spec.env)
                params = StdioServerParameters(
                    command=spec.command or "",
                    args=list(spec.args),
                    env=merged_env,
                )
                read_stream, write_stream = await stack.enter_async_context(stdio_client(params))

            session = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await session.initialize()
            self._sessions[spec.name] = _WarmSession(
                spec=spec, fingerprint=fp, stack=stack, session=session
            )
            return session
        except Exception:
            try:
                await stack.aclose()
            except Exception:
                pass
            raise

    async def list_tools(
        self, spec: McpServerSpec, refresh: bool = False
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return (tools, from_cache). Connects lazily only on cache miss or refresh."""
        if not refresh:
            cached = self.index.get_cached_mcp_tools(spec.name)
            if cached is not None:
                return cached, True

        async with self._lock_for(spec.name):
            if not refresh:
                cached = self.index.get_cached_mcp_tools(spec.name)
                if cached is not None:
                    return cached, True
            session = await self._connect(spec)
            resp = await session.list_tools()
            tools = [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "inputSchema": (
                        getattr(t, "input_schema", None)
                        or getattr(t, "inputSchema", None)
                        or {}
                    ),
                }
                for t in resp.tools
            ]
            self.index.cache_mcp_tools(
                spec.name,
                tools,
                scope=spec.scope,
                transport=spec.transport,
                source=spec.source,
            )
            return tools, False

    async def call_tool(
        self, spec: McpServerSpec, tool_name: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Lazily connect and forward call_tool to downstream MCP server (retries once on stale session)."""
        args = arguments or {}
        last_exc: Exception | None = None
        for attempt in range(2):
            async with self._lock_for(spec.name):
                session = await self._connect(spec)
            try:
                result = await session.call_tool(tool_name, args)
                content_blocks: list[dict[str, Any]] = []
                for block in result.content:
                    if hasattr(block, "text"):
                        content_blocks.append({"type": "text", "text": block.text})
                    elif hasattr(block, "model_dump"):
                        content_blocks.append(block.model_dump())
                    else:
                        content_blocks.append({"type": "raw", "value": str(block)})
                is_err = bool(getattr(result, "is_error", getattr(result, "isError", False)))
                structured = getattr(
                    result, "structured_content", getattr(result, "structuredContent", None)
                )
                payload: dict[str, Any] = {
                    "server": spec.name,
                    "tool": tool_name,
                    "isError": is_err,
                    "content": content_blocks,
                }
                if structured is not None:
                    payload["structuredContent"] = structured
                return payload
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    await self._drop_session(spec.name)
                    continue
                raise
        raise RuntimeError(f"Failed calling {spec.name}.{tool_name}: {last_exc}")

    async def close_all(self) -> None:
        for name in list(self._sessions):
            await self._drop_session(name)
