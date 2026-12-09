"""FastMCP gateway server exposing unified lazy Skill + MCP discovery and proxy execution."""
from __future__ import annotations

from contextlib import asynccontextmanager
import json
import time
from typing import Any
from urllib.parse import unquote, urlparse

try:
    from mcp.server.mcpserver import Context, MCPServer
except ImportError:  # pragma: no cover - mcp 1.x fallback
    from mcp.server.fastmcp import Context, FastMCP as MCPServer  # type: ignore[no-redef]

from mcp.types import ToolAnnotations

from .config import GatewayConfig, load_config
from .index import DEFAULT_MAX_SKILL_CHARS, SkillGateIndex, tokenize_query
from .output import DEFAULT_MAX_OUTPUT_CHARS, guard_payload_output, spill_dir_for
from .persistence import get_active_persistent_skills, persist_skill, unpersist_skill
from .proxy import McpProxyPool
from .scope import resolve_mcp_scope, resolve_mcp_scope_detailed


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _compact_desc(text: str, max_len: int = 180) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= max_len:
        return collapsed
    return collapsed[: max_len - 1].rstrip() + "…"


def _match_tool(tool: dict[str, Any], query: str) -> bool:
    q_low = query.lower().strip()
    if not q_low:
        return True
    name = str(tool.get("name") or "")
    desc = str(tool.get("description") or "")
    if q_low in name.lower() or q_low in desc.lower():
        return True
    tokens = tokenize_query(query)
    if not tokens:
        return False
    hay = (name.replace("_", " ").replace("-", " ") + " " + desc).lower()
    return all(tok in hay for tok in tokens)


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
    pinned_skills: dict[str, dict[str, Any]] = {}
    spill_dir = spill_dir_for(cfg.db_path)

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
        persisted = get_active_persistent_skills(cfg, effective_cwd)
        if persisted["global"] or persisted["project"]:
            out["persistent_skills"] = persisted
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
    async def load_skill(
        name: str,
        include_references: bool = False,
        pin: bool = False,
        persist: str | None = None,
        cwd: str | None = None,
        reason: str = "",
        max_chars: int = DEFAULT_MAX_SKILL_CHARS,
        outline: bool = False,
        ctx: Context | None = None,
    ) -> str:
        """Load SKILL.md (with size guard / optional outline) and list bundled references/scripts.

        - Set pin=True for multi-step/whole-session tracking in memory.
        - Set persist="project" (requires cwd) or persist="global" (capped at 3, only when user asks)
          to carry the skill across future sessions.
        """
        try:
            data = index.load_skill(
                name,
                include_references=include_references,
                max_chars=max_chars,
                outline=outline,
            )
        except KeyError as exc:
            suggestions = index.search_skills(name, limit=5)
            return _json({"error": str(exc), "suggestions": suggestions})

        effective_cwd = await _resolve_cwd(cwd, ctx)
        if persist:
            try:
                p_res = persist_skill(
                    cfg,
                    name,
                    scope=persist,
                    cwd=effective_cwd,
                    reason=reason,
                )
                data["persisted"] = persist
                data["persistent_skills"] = p_res["persistent_skills"]
                pin = True
            except ValueError as exc:
                data["persist_error"] = str(exc)

        if pin:
            pinned_skills[name] = {
                "name": name,
                "path": data["path"],
                "reason": reason,
                "pinned_at": time.time(),
            }
        data["pinned"] = name in pinned_skills
        data["session_pinned_skills"] = sorted(pinned_skills)
        return _json(data)

    @mcp.tool(
        name="session_skills",
        annotations=ToolAnnotations(
            title="Manage Session-Pinned and Persistent Skills",
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=False,
        ),
    )
    async def session_skills(
        action: str = "list",
        name: str | None = None,
        scope: str = "session",
        cwd: str | None = None,
        reason: str = "",
        ctx: Context | None = None,
    ) -> str:
        """List, pin/unpin (session), or persist/unpersist (project or capped global) skills."""
        act = (action or "list").strip().lower()
        effective_cwd = await _resolve_cwd(cwd, ctx)

        if act == "list":
            return _json(
                {
                    "pinned_skills": list(pinned_skills.values()),
                    "count": len(pinned_skills),
                    "persistent_skills": get_active_persistent_skills(cfg, effective_cwd),
                }
            )
        if act == "clear":
            cleared = len(pinned_skills)
            pinned_skills.clear()
            return _json(
                {
                    "cleared": cleared,
                    "pinned_skills": [],
                    "persistent_skills": get_active_persistent_skills(cfg, effective_cwd),
                }
            )

        if act in ("persist", "unpersist", "pin", "unpin"):
            if not name:
                return _json({"error": f"Parameter 'name' is required for action={act!r}."})

            if act == "persist" or (act == "pin" and scope in ("project", "global")):
                try:
                    loaded = index.load_skill(name, include_references=False, outline=True)
                except KeyError as exc:
                    return _json({"error": str(exc), "suggestions": index.search_skills(name, limit=5)})
                target_scope = scope if scope in ("project", "global") else "project"
                try:
                    p_res = persist_skill(
                        cfg,
                        name,
                        scope=target_scope,
                        cwd=effective_cwd,
                        reason=reason,
                    )
                except ValueError as exc:
                    return _json({"error": str(exc)})
                pinned_skills[name] = {
                    "name": name,
                    "path": loaded["path"],
                    "reason": reason,
                    "pinned_at": time.time(),
                }
                return _json(
                    {
                        "persisted": name,
                        "scope": target_scope,
                        "key": p_res["key"],
                        "pinned_skills": list(pinned_skills.values()),
                        "persistent_skills": p_res["persistent_skills"],
                    }
                )

            if act == "unpersist" or (act == "unpin" and scope in ("project", "global", "all")):
                unp_scope = scope if scope in ("project", "global", "all") else "all"
                u_res = unpersist_skill(cfg, name, scope=unp_scope, cwd=effective_cwd)
                pinned_removed = pinned_skills.pop(name, None) is not None
                return _json(
                    {
                        "removed": u_res["removed"] or pinned_removed,
                        "pinned_skills": list(pinned_skills.values()),
                        "persistent_skills": u_res["persistent_skills"],
                    }
                )

            if act == "pin":
                try:
                    loaded = index.load_skill(name, include_references=False, outline=True)
                except KeyError as exc:
                    return _json({"error": str(exc), "suggestions": index.search_skills(name, limit=5)})
                pinned_skills[name] = {
                    "name": name,
                    "path": loaded["path"],
                    "reason": reason,
                    "pinned_at": time.time(),
                }
                return _json({"pinned": name, "pinned_skills": list(pinned_skills.values())})

            removed = pinned_skills.pop(name, None) is not None
            return _json({"removed": removed, "pinned_skills": list(pinned_skills.values())})

        return _json(
            {
                "error": (
                    f"Unsupported action {action!r}. "
                    "Use 'list', 'pin', 'unpin', 'clear', 'persist', or 'unpersist'."
                )
            }
        )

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
        include_schema: bool = False,
        limit: int = 50,
        offset: int = 0,
        refresh: bool = False,
        ctx: Context | None = None,
    ) -> str:
        """Lazily connect (or read SQLite cache) and list tools for an in-scope MCP.

        Returns compact tool names + 1-line descriptions by default to save tokens.
        Call get_mcp_tool_schema(server, tools=[...]) for exact parameter schemas.
        """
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
        all_tools, from_cache = await pool.list_tools(spec, refresh=refresh)
        matched = [t for t in all_tools if _match_tool(t, query)] if query else all_tools
        start = max(0, offset)
        count = max(1, limit)
        sliced = matched[start : start + count]

        if include_schema:
            out_tools: list[dict[str, Any]] = sliced
        else:
            out_tools = [
                {"name": t["name"], "description": _compact_desc(t.get("description") or "")}
                for t in sliced
            ]

        payload: dict[str, Any] = {
            "server": server,
            "scope": spec.scope,
            "from_cache": from_cache,
            "total_tools": len(all_tools),
            "matched_tools": len(matched),
            "returned": len(out_tools),
            "offset": start,
            "has_more": start + len(out_tools) < len(matched),
            "tools": out_tools,
        }
        if not include_schema:
            payload["hint"] = "Call get_mcp_tool_schema(server, tools=[...]) for exact parameter schemas."
        return _json(payload)

    @mcp.tool(
        name="get_mcp_tool_schema",
        annotations=ToolAnnotations(
            title="Get Full Input Schema for Specific MCP Tools",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        ),
    )
    async def get_mcp_tool_schema(
        server: str,
        tools: str | list[str],
        cwd: str | None = None,
        refresh: bool = False,
        ctx: Context | None = None,
    ) -> str:
        """Return full inputSchema definitions only for the requested tool name(s)."""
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

        all_tools, from_cache = await pool.list_tools(spec, refresh=refresh)
        by_name = {t["name"]: t for t in all_tools}

        if isinstance(tools, str):
            stripped = tools.strip()
            if stripped in by_name or "," not in stripped:
                requested = [stripped] if stripped else []
            else:
                requested = [part.strip() for part in stripped.split(",") if part.strip()]
        else:
            requested = [str(t).strip() for t in tools if str(t).strip()]

        schemas: list[dict[str, Any]] = []
        missing: list[str] = []
        for name in requested:
            found = by_name.get(name)
            if found is not None:
                schemas.append(found)
            else:
                missing.append(name)

        out: dict[str, Any] = {
            "server": server,
            "scope": spec.scope,
            "from_cache": from_cache,
            "schemas": schemas,
            "missing": missing,
        }
        if missing:
            sug: dict[str, list[str]] = {}
            for m in missing:
                hits = [t["name"] for t in all_tools if _match_tool(t, m)][:5]
                if not hits:
                    m_low = m.lower()
                    hits = [t["name"] for t in all_tools if m_low in t["name"].lower()][:5]
                sug[m] = hits
            out["suggestions"] = sug
        return _json(out)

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
        max_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
        save_to_file: bool = False,
        ctx: Context | None = None,
    ) -> str:
        """Lazily connect to an in-scope downstream MCP server and execute one of its tools.

        Large outputs (> max_chars) are automatically saved to disk and returned as a compact
        preview + saved_path so they do not bloat context.
        """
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
        guarded = guard_payload_output(
            result,
            spill_dir=spill_dir,
            label=f"{server}_{tool}",
            max_chars=max_chars,
            save_to_file=save_to_file,
        )
        return _json(guarded)

    @mcp.tool(
        name="list_mcp_resources",
        annotations=ToolAnnotations(
            title="List Resources for an In-Scope MCP Server",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        ),
    )
    async def list_mcp_resources(
        server: str,
        cwd: str | None = None,
        query: str | None = None,
        limit: int = 50,
        ctx: Context | None = None,
    ) -> str:
        """Lazily connect and list resources and URI templates exposed by an in-scope MCP server."""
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
        data = await pool.list_resources(spec)
        cap = max(1, limit)
        if query:
            q_low = query.lower()
            data["resources"] = [
                r
                for r in data["resources"]
                if q_low in (r.get("uri", "") + " " + r.get("name", "") + " " + r.get("description", "")).lower()
            ]
            data["templates"] = [
                t
                for t in data["templates"]
                if q_low
                in (t.get("uriTemplate", "") + " " + t.get("name", "") + " " + t.get("description", "")).lower()
            ]
        data["resources"] = data["resources"][:cap]
        data["templates"] = data["templates"][:cap]
        return _json(data)

    @mcp.tool(
        name="read_mcp_resource",
        annotations=ToolAnnotations(
            title="Read a Resource from an In-Scope MCP Server",
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        ),
    )
    async def read_mcp_resource(
        server: str,
        uri: str,
        cwd: str | None = None,
        max_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
        save_to_file: bool = False,
        ctx: Context | None = None,
    ) -> str:
        """Lazily connect and read an MCP resource URI (auto-spills large content to disk)."""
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
        result = await pool.read_resource(spec, uri)
        guarded = guard_payload_output(
            result,
            spill_dir=spill_dir,
            label=f"{server}_res_{uri}",
            max_chars=max_chars,
            save_to_file=save_to_file,
        )
        return _json(guarded)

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
                "pinned_skills": list(pinned_skills.values()),
                "persistent_skills": get_active_persistent_skills(cfg, effective_cwd),
                "spill_dir": str(spill_dir),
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

    mcp._skillgate_pool = pool  # type: ignore[attr-defined]
    return mcp
