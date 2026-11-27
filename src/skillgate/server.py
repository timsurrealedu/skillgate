"""FastMCP gateway server exposing unified lazy Skill + MCP discovery and proxy execution."""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

try:
    from mcp.server.mcpserver import Context, MCPServer
except ImportError:  # pragma: no cover - mcp 1.x fallback
    from mcp.server.fastmcp import Context, FastMCP as MCPServer  # type: ignore[no-redef]

from mcp.types import ToolAnnotations

from .config import GatewayConfig, load_config
from .index import SkillGateIndex
from .proxy import McpProxyPool
from .scope import resolve_mcp_scope, resolve_mcp_scope_detailed


def _json(data: Any) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False)


def _file_uri_to_path(uri: str) -> str | None:
    parsed = urlparse(str(uri))
    if parsed.scheme == "file":
        path = unquote(parsed.path)
        # Handle Windows /C:/... URI form
        if len(path) >= 3 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        return path
    return None


async def _resolve_cwd(cwd: str | None, ctx: Context | None) -> str | None:
    if cwd:
        return cwd
    if ctx is not None:
        try:
            roots_result = await ctx.session.list_roots()
            for root in getattr(roots_result, "roots", []) or []:
                converted = _file_uri_to_path(str(root.uri))
                if converted:
                    return converted
        except Exception:
            pass
    return None


def create_server(config: GatewayConfig | None = None) -> MCPServer:
    """Create an MCPServer('skillgate_mcp') instance wired to config, index, and proxy pool."""
    cfg = config or load_config()
    index = SkillGateIndex(cfg)
    pool = McpProxyPool(index)

    @asynccontextmanager
    async def lifespan(_app: MCPServer):
        try:
            yield
        finally:
            await pool.close_all()

    mcp = MCPServer("skillgate_mcp", lifespan=lifespan)

    @mcp.tool(
        name="search_capabilities",
        annotations=ToolAnnotations(
            title="Search Skills and In-Scope MCPs",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    async def search_capabilities(
        query: str,
        cwd: str | None = None,
        kind: str = "all",
        limit: int = 8,
        ctx: Context | None = None,
    ) -> str:
        """Search all installed skills (active + optional) and in-scope MCP servers/tools.

        Always pass cwd (current project/workspace path) so project-scoped MCPs
        (.mcp.json, .codex/config.toml, .zed/settings.json, or arch_project_roots)
        are resolved automatically on Antigravity, DSH, Reasonix, Claude, Codex, Zed, and Kiro.
        """
        effective_cwd = await _resolve_cwd(cwd, ctx)
        project_root, detected_profiles, in_scope = resolve_mcp_scope_detailed(cfg, cwd=effective_cwd)
        out: dict[str, Any] = {
            "query": query,
            "cwd": effective_cwd,
            "detected_project_root": str(project_root) if project_root else None,
            "detected_profiles": detected_profiles,
            "in_scope_mcps": {
                name: {"scope": spec.scope, "transport": spec.transport}
                for name, spec in sorted(in_scope.items())
            },
        }
        if kind in ("all", "skills"):
            out["skills"] = index.search_skills(query, limit=limit)
        if kind in ("all", "mcp"):
            out["mcp_matches"] = index.search_mcp(query, cwd=effective_cwd, limit=limit)
        return _json(out)

    @mcp.tool(
        name="load_skill",
        annotations=ToolAnnotations(
            title="Load Skill Instructions",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        ),
    )
    async def load_skill(name: str, include_references: bool = False) -> str:
        """Load the full SKILL.md and list bundled references/scripts for a skill."""
        try:
            return _json(index.load_skill(name, include_references=include_references))
        except KeyError as exc:
            suggestions = index.search_skills(name, limit=5)
            return _json({"error": str(exc), "suggestions": suggestions})

    @mcp.tool(
        name="list_mcp_tools",
        annotations=ToolAnnotations(
            title="List Tools for an In-Scope MCP Server",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        ),
    )
    async def list_mcp_tools(
        server: str,
        cwd: str | None = None,
        query: str | None = None,
        refresh: bool = False,
        ctx: Context | None = None,
    ) -> str:
        """Lazily connect (or read SQLite cache) and return tool schemas for an in-scope MCP."""
        effective_cwd = await _resolve_cwd(cwd, ctx)
        _, in_scope = resolve_mcp_scope(cfg, cwd=effective_cwd)
        spec = in_scope.get(server)
        if spec is None:
            return _json(
                {
                    "error": f"MCP server '{server}' is not in scope for cwd={effective_cwd!r}.",
                    "available_servers": sorted(in_scope),
                }
            )
        tools, from_cache = await pool.list_tools(spec, refresh=refresh)
        if query:
            q_low = query.lower()
            tools = [
                t
                for t in tools
                if q_low in t["name"].lower() or q_low in (t.get("description") or "").lower()
            ]
        return _json(
            {
                "server": server,
                "scope": spec.scope,
                "from_cache": from_cache,
                "tool_count": len(tools),
                "tools": tools,
            }
        )

    @mcp.tool(
        name="call_mcp_tool",
        annotations=ToolAnnotations(
            title="Call a Tool on an In-Scope Downstream MCP",
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=True,
        ),
    )
    async def call_mcp_tool(
        server: str,
        tool: str,
        arguments: dict[str, Any] | None = None,
        cwd: str | None = None,
        ctx: Context | None = None,
    ) -> str:
        """Lazily connect to an in-scope downstream MCP server and execute one of its tools."""
        effective_cwd = await _resolve_cwd(cwd, ctx)
        _, in_scope = resolve_mcp_scope(cfg, cwd=effective_cwd)
        spec = in_scope.get(server)
        if spec is None:
            return _json(
                {
                    "error": f"MCP server '{server}' is not in scope for cwd={effective_cwd!r}.",
                    "available_servers": sorted(in_scope),
                }
            )
        result = await pool.call_tool(spec, tool, arguments or {})
        return _json(result)

    @mcp.tool(
        name="gateway_status",
        annotations=ToolAnnotations(
            title="SkillGate Status and Active Scope",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )
    async def gateway_status(cwd: str | None = None, ctx: Context | None = None) -> str:
        """Report indexed skill counts, cached MCP tools, warm downstream connections, and resolved cwd scope."""
        effective_cwd = await _resolve_cwd(cwd, ctx)
        index.ensure_skills_fresh()
        project_root, detected_profiles, in_scope = resolve_mcp_scope_detailed(cfg, cwd=effective_cwd)
        return _json(
            {
                "stats": index.stats(),
                "platform": cfg.platform,
                "cwd": effective_cwd,
                "detected_project_root": str(project_root) if project_root else None,
                "detected_profiles": detected_profiles,
                "warm_connections": pool.warm_servers(),
                "in_scope_mcps": {
                    name: {
                        "scope": spec.scope,
                        "transport": spec.transport,
                        "source": spec.source,
                    }
                    for name, spec in sorted(in_scope.items())
                },
            }
        )

    return mcp
