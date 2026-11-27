---
name: skillgate
description: Unified lazy router for all installed skills (active + optional) and project-scoped MCP tools. Whenever a task matches a specialized domain (UI/frontend, DB/ORM, AppSec/RE, LLM fine-tuning/Colab, video/audio, Android, planning/review) or needs an MCP tool not directly attached in your session (such as rea, ghidra, or ida), call search_capabilities with your current cwd first, then load_skill or call_mcp_tool.
---

# SkillGate Router

Use the `skillgate` MCP server as a single gateway instead of loading hundreds of skills or heavy MCP tool schemas upfront:

1. **Discover first:** Call `search_capabilities(query=..., cwd=<workspace_path>)`. Always pass `cwd` so project-scoped MCPs (`.mcp.json`, `.codex/config.toml`, `.zed/settings.json`, or configured `arch_project_roots`) resolve automatically across Antigravity, DSH, Reasonix, Claude, Codex, Zed, and Kiro.
2. **Load skill on demand:** Call `load_skill(name=...)` to read the matching `SKILL.md` and see any `references/` or `scripts/` paths, then follow it.
3. **Proxy MCP tools lazily:** Call `list_mcp_tools(server=..., cwd=...)` and `call_mcp_tool(server=..., tool=..., arguments=..., cwd=...)` when you need a downstream MCP server.
