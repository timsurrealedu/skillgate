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
try:
    from mcp.shared.exceptions import MCPError as McpError
except ImportError:  # pragma: no cover - mcp 1.x fallback
    from mcp.shared.exceptions import McpError  # type: ignore[no-redef]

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

    async def list_resources(self, spec: McpServerSpec) -> dict[str, Any]:
        """Lazily connect and list resources + templates exposed by a downstream MCP server."""
        last_exc: Exception | None = None
        for attempt in range(2):
            async with self._lock_for(spec.name):
                session = await self._connect(spec)
            try:
                supported = True
                note: str | None = None
                resources: list[dict[str, Any]] = []
                templates: list[dict[str, Any]] = []

                try:
                    resp = await session.list_resources()
                    for r in getattr(resp, "resources", []) or []:
                        item: dict[str, Any] = {"uri": str(r.uri)}
                        name = getattr(r, "name", "") or ""
                        desc = getattr(r, "description", "") or ""
                        mime = getattr(r, "mime_type", getattr(r, "mimeType", None))
                        if name:
                            item["name"] = name
                        if desc:
                            item["description"] = desc
                        if mime:
                            item["mimeType"] = mime
                        resources.append(item)
                except McpError as exc:
                    supported = False
                    note = f"Resources not supported or unavailable: {exc}"

                if supported:
                    try:
                        t_resp = await session.list_resource_templates()
                        for t in getattr(t_resp, "resourceTemplates", getattr(t_resp, "resource_templates", [])) or []:
                            tpl = getattr(t, "uri_template", getattr(t, "uriTemplate", ""))
                            t_item: dict[str, Any] = {"uriTemplate": str(tpl)}
                            name = getattr(t, "name", "") or ""
                            desc = getattr(t, "description", "") or ""
                            mime = getattr(t, "mime_type", getattr(t, "mimeType", None))
                            if name:
                                t_item["name"] = name
                            if desc:
                                t_item["description"] = desc
                            if mime:
                                t_item["mimeType"] = mime
                            templates.append(t_item)
                    except McpError:
                        pass

                out: dict[str, Any] = {
                    "server": spec.name,
                    "scope": spec.scope,
                    "supported": supported,
                    "resources": resources,
                    "templates": templates,
                }
                if note:
                    out["note"] = note
                return out
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    await self._drop_session(spec.name)
                    continue
                raise
        raise RuntimeError(f"Failed listing resources for {spec.name}: {last_exc}")

    async def read_resource(self, spec: McpServerSpec, uri: str) -> dict[str, Any]:
        """Lazily connect and read a resource URI from a downstream MCP server."""
        last_exc: Exception | None = None
        for attempt in range(2):
            async with self._lock_for(spec.name):
                session = await self._connect(spec)
            try:
                result = await session.read_resource(uri)
                items: list[dict[str, Any]] = []
                for content in getattr(result, "contents", []) or []:
                    item_uri = str(getattr(content, "uri", uri))
                    mime = getattr(content, "mime_type", getattr(content, "mimeType", None))
                    if hasattr(content, "text") and content.text is not None:
                        entry: dict[str, Any] = {"uri": item_uri, "text": content.text}
                        if mime:
                            entry["mimeType"] = mime
                        items.append(entry)
                    elif hasattr(content, "blob") and content.blob is not None:
                        entry = {
                            "uri": item_uri,
                            "blob": content.blob,
                            "blobBytes": len(content.blob),
                        }
                        if mime:
                            entry["mimeType"] = mime
                        items.append(entry)
                    else:
                        items.append({"uri": item_uri, "value": str(content)})
                return {
                    "server": spec.name,
                    "uri": uri,
                    "contents": items,
                }
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    await self._drop_session(spec.name)
                    continue
                raise
        raise RuntimeError(f"Failed reading resource {uri} from {spec.name}: {last_exc}")

    async def close_all(self) -> None:
        for name in list(self._sessions):
            await self._drop_session(name)
