# skillgate

Cross-harness unified **Skill + MCP Lazy Gateway** with SQLite FTS5/BM25 routing and automatic project-scoped MCP resolution.

## Why `skillgate`?

1. **Solves the 500+ skill context-bloat & catalog-truncation problem:** Instead of injecting dozens or hundreds of skill descriptions into every prompt, agents attach one tiny `skillgate` meta-skill + one 5-tool MCP server and dynamically discover and load `SKILL.md` files on demand.
2. **Fixes project-scoped MCPs for global-only harnesses (Antigravity / AGY, DSH, Reasonix):** Harnesses like Claude Code, Codex CLI, Zed, and Kiro read project-local MCP configs natively, while Antigravity, DSH, and Reasonix only load global MCP configs. `skillgate` resolves project-scoped MCPs from `.mcp.json`, `.codex/config.toml`, `.zed/settings.json`, catalog `arch_project_roots` / `windows_project_roots`, and mutually-exclusive game-engine / domain profiles (`unreal`, `unity`, `roblox`, `blender3d`, `mobile`, `re`) from workspace markers (plus running editor processes on Windows), then lazily connects and proxies tool calls only when needed.

## MCP Tools Exposed (`skillgate_mcp`)

- `search_capabilities(query, cwd=None, kind="all", limit=8)` — FTS5 + BM25 search across all indexed skills and in-scope MCP servers/tools.
- `load_skill(name, include_references=False)` — Reads the full `SKILL.md` and lists bundled `references/` and `scripts/`.
- `list_mcp_tools(server, cwd=None, query=None, refresh=False)` — Returns tool schemas from SQLite cache or lazily connects to the downstream MCP server.
- `call_mcp_tool(server, tool, arguments=None, cwd=None)` — Lazily spawns/connects to the downstream MCP server and forwards the call.
- `gateway_status(cwd=None)` — Reports index counts, warm connections, detected project root, and active global vs. project-scoped MCPs.

## Quickstart

```bash
uv sync

# Initialize ~/.config/skillgate/config.json (example pointing at an ArchWindows skill/catalog tree)
uv run skillgate init --archwindows /path/to/ArchWindows

# Build SQLite FTS5 skill index
uv run skillgate index

# Safely install a new skill (stages without -g, copies to skills-optional/, updates INDEX.md, reindexes)
uv run skillgate install owner/repo --skill my-new-skill

# Inspect resolved global + project MCP scope for any directory
uv run skillgate status --cwd /path/to/project

# Search skills and in-scope MCPs
uv run skillgate search "supabase rls postgres" --cwd /path/to/project

# Run trigger-recall benchmark
uv run skillgate eval

# Start FastMCP stdio server
uv run skillgate serve
```

## Wiring Into Any MCP Harness

Point your harness (`codex`, `claude`, `antigravity`, `kiro`, `reasonix`, `zed`, `dsh`) at:

```json
{
  "skillgate": {
    "command": "uv",
    "args": ["run", "--directory", "/path/to/skillgate", "skillgate", "serve"]
  }
}
```

And copy `skill/skillgate/SKILL.md` into your active skills folder.

## Agent Rules (Installing New Skills & MCPs)

Add a short routing block to your harness instruction files (`GEMINI.md`, `CLAUDE.md`, `AGENTS.md`) so agents never bypass `skillgate` with `-g` or pollute global MCP configs:

```markdown
- **New skills:** Never run `npx skills add ... -g`. Use `uv run --directory /path/to/skillgate skillgate install <source> --skill <name...>`.
- **New MCPs:** Put heavy or repo-specific MCPs in `<project>/.mcp.json` (`skillgate` resolves them automatically via `cwd` across all harnesses including Antigravity, DSH, and Reasonix). Put shared lean MCPs in your global catalog.
```

## Testing

```bash
uv run pytest -v
```
