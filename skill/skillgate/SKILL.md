---
name: skillgate
description: Unified lazy router for all installed skills (active + optional) and project-scoped MCP tools, plus safe skill/MCP installation. Whenever a task matches a specialized domain (UI/frontend, DB/ORM, AppSec/RE, LLM fine-tuning/Colab, video/audio, Android, planning/review), needs an unattached MCP tool (such as rea, ghidra, or ida), or asks to install new skills/MCPs, call search_capabilities with cwd first or follow the skillgate install and mcp-catalog rules.
---

# SkillGate Router

Use the `skillgate` MCP server as a single gateway instead of loading hundreds of skills or heavy MCP tool schemas upfront:

1. **Discover first:** Call `search_capabilities(query=..., cwd=<workspace_path>)`. Always pass `cwd` so project-scoped MCPs (`.mcp.json`, `.codex/config.toml`, `.zed/settings.json`, or configured `arch_project_roots`) resolve automatically across Antigravity, DSH, Reasonix, Claude, Codex, Zed, and Kiro.
2. **Load skill on demand:** Call `load_skill(name=...)` to read the matching `SKILL.md` and see any `references/` or `scripts/` paths, then follow it.
3. **Proxy MCP tools lazily:** Call `list_mcp_tools(server=..., cwd=...)` and `call_mcp_tool(server=..., tool=..., arguments=..., cwd=...)` when you need a downstream MCP server.
4. **Installing new skills or MCPs:**
   - **Skills:** Never run `npx skills add ... -g`. Always run `uv run --directory <skillgate_dir> skillgate install <source> --skill <name...>` (use `--full-depth` for nested repos, `--force` to update in place without duplicating across `skills/` and `skills-optional/`, `--target active` only if requested).
   - **MCPs:** Put repo-specific/heavy MCPs in `<project>/.mcp.json` (or `arch_project` + `arch_project_roots` in `mcp-catalog.json`); put shared lean global or Windows-only MCPs in `mcp-catalog.json` and run `python -B apply_mcp_catalog.py`.
