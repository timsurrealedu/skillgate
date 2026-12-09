---
name: skillgate
description: Unified lazy router for all installed skills (active + optional) and project-scoped MCP tools/resources, plus safe skill/MCP installation. Whenever a task matches a specialized domain, the user invokes /use <skill>, you need an unattached MCP tool or resource (such as rea, ghidra, ida, unreal, blender), or you need to install new skills/MCPs, call search_capabilities with cwd first or follow the skillgate install and mcp-catalog rules.
---

# SkillGate Router

Use the `skillgate` MCP server as your single startup gateway instead of attaching dozens of MCPs or loading hundreds of skills upfront (all global and project-scoped MCPs load lazily through `skillgate`):

1. **Discover first:** Call `search_capabilities(query=..., cwd=<workspace_path>)`. Always pass `cwd` so project-scoped MCPs (`.mcp.json`, `.codex/config.toml`, `.zed/settings.json`, or configured project roots) resolve automatically across Antigravity, DSH, Reasonix, Claude, Codex, Zed, and Kiro. When `search_capabilities` marks a skill with `default_for_domain` (e.g. `raea` for video, `earshot` for audio, or your configured UI default), load that default unless the user explicitly requested a different sibling skill.
2. **Load skill on demand (with size guard & 2-scope persistence):**
   - Call `load_skill(name=..., pin=False)` for one-shot tasks (`outline=True` or `max_chars` prevents 40–95 KB skills from flooding context).
   - Call `load_skill(name=..., pin=True, reason=...)` for multi-step/whole-session skills.
   - Call `load_skill(name=..., persist="project", cwd=...)` to persist a skill across sessions for that project, or `persist="global"` (capped at 3) only when the user explicitly asks.
   - Manage pinned/persisted skills without moving files on disk via `session_skills(action="list"|"pin"|"unpin"|"persist"|"unpersist"|"clear")`.
3. **Progressive MCP tool & resource flow:**
   - **Menu first:** Call `list_mcp_tools(server=..., cwd=..., query=...)` (returns compact names + 1-line descriptions by default).
   - **Schema second:** Call `get_mcp_tool_schema(server=..., tools=[...], cwd=...)` only for the 1–3 tools you need.
   - **Execute safely:** Call `call_mcp_tool(server=..., tool=..., arguments=..., cwd=...)`. Oversized outputs automatically spill to disk (`saved_path`) with a short head/tail preview so they do not bloat context.
   - **Resources:** Call `list_mcp_resources(server=..., cwd=...)` and `read_mcp_resource(server=..., uri=..., cwd=...)` when a server exposes MCP resources.
   - **Shell piping (optional):** Run `uv run --directory <skillgate_dir> skillgate call <server> <tool> --cwd <path> --args '{...}' --raw | jq ...` when you want to filter large outputs in the shell before reading them.
4. **Installing new skills or MCPs:**
   - **Skills:** Never run `npx skills add ... -g`. Always run `uv run --directory <skillgate_dir> skillgate install <source> --skill <name...>` (use `--full-depth` for nested repos, `--force` to update in place without duplicating across `skills/` and `skills-optional/`, `--target active` only if explicitly requested).
   - **MCPs:** Put repo-specific/heavy MCPs in `<project>/.mcp.json` (or `arch_project` / `windows_project` + project roots in `mcp-catalog.json`); put shared lean global or Windows-only MCPs in `mcp-catalog.json` and run `python -B apply_mcp_catalog.py`.
