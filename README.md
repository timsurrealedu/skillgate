# skillgate

Cross-harness unified **Skill + MCP Lazy Gateway** with SQLite FTS5/BM25 routing, progressive tool schemas, large-output spill-to-file protection, MCP resources, and automatic project-scoped MCP resolution.

## Why `skillgate`?

1. **Eliminates startup skill bloat + deterministic domain defaults:** Instead of injecting 90–500+ skill descriptions into every prompt, harnesses keep only `skillgate` and `use` (`/use <skill>`) active at startup while all other skills stay in `skills-optional/` and load on demand (with optional in-session pinning for multi-step workflows and configurable `domain_defaults` preference routing so preferred defaults like `timmy-touch` / `raea` / `earshot` rank #1 unless you explicitly ask for a sibling skill).
2. **Progressive MCP tool disclosure + output protection:** `list_mcp_tools` returns a compact menu (`name` + 1-line summary) by default, `get_mcp_tool_schema` fetches full `inputSchema` only for the tools you pick, and `call_mcp_tool` / `read_mcp_resource` automatically spill oversized outputs to disk (`~/.cache/skillgate/outputs/`) with a short head/tail preview.
3. **Fixes project-scoped MCPs for global-only harnesses (Antigravity / AGY, DSH, Reasonix):** Resolves project-scoped MCPs from `.mcp.json`, `.codex/config.toml`, `.zed/settings.json`, catalog `arch_project_roots` / `windows_project_roots`, and mutually-exclusive game-engine / domain profiles (`unreal`, `unity`, `roblox`, `blender3d`, `mobile`, `re`) from workspace markers (plus running editor processes on Windows), then lazily connects and proxies tool/resource calls only when needed.
4. **Guards against corrupt skill frontmatter breaking agent harnesses:** Strictly validates and auto-fixes duplicate YAML mapping keys during `skillgate install` and via `skillgate lint --fix`.

## MCP Tools Exposed (`skillgate_mcp` — 9 Tools)

- `search_capabilities(query, cwd=None, kind="all", limit=8)` — FTS5 + BM25 search across all indexed skills and in-scope MCP servers/tools.
- `load_skill(name, include_references=False, pin=False, persist=None, cwd=None, reason="", max_chars=16000, outline=False)` — Reads `SKILL.md` (with automatic large-skill truncation + line-numbered `headings` TOC or `outline=True`), lists bundled `references/` and `scripts/`, and optionally pins in session memory or persists across sessions (`persist="project"` or capped `persist="global"`).
- `session_skills(action="list", name=None, scope="session", cwd=None, reason="")` — Lists, pins/unpins (session), or persists/unpersists (`project` per `cwd` or capped `global`) skills in `persistent-skills.json` without moving files on disk.
- `list_mcp_tools(server, cwd=None, query=None, include_schema=False, limit=50, offset=0, refresh=False)` — Returns compact tool summaries from SQLite cache or lazily connects to the downstream MCP server.
- `get_mcp_tool_schema(server, tools, cwd=None, refresh=False)` — Returns full `inputSchema` definitions only for the requested tool name(s).
- `call_mcp_tool(server, tool, arguments=None, cwd=None, max_chars=12000, save_to_file=False)` — Lazily connects and executes a tool; spills large outputs to disk with a head/tail preview.
- `list_mcp_resources(server, cwd=None, query=None, limit=50)` — Lists resources and URI templates exposed by an in-scope MCP server.
- `read_mcp_resource(server, uri, cwd=None, max_chars=12000, save_to_file=False)` — Reads an MCP resource URI (with spill-to-file protection).
- `gateway_status(cwd=None)` — Reports index counts, warm connections, session-pinned skills, spill directory, detected project root, and active global vs. project-scoped MCPs.

## Quickstart

```bash
uv sync

# Initialize ~/.config/skillgate/config.json (example pointing at an ArchWindows skill/catalog tree)
uv run skillgate init --archwindows /path/to/ArchWindows

# Build SQLite FTS5 skill index
uv run skillgate index

# Lint and validate skill YAML frontmatter across all skill directories
uv run skillgate lint --fix

# Safely install a new skill into skills-optional/ and record provenance in skill-sources.json
uv run skillgate install owner/repo --skill my-new-skill

# Scan all installed skills (active + optional) and update tracked repos from upstream git
uv run skillgate update
uv run skillgate update --dry-run

# Inspect resolved global + project MCP scope for any directory
uv run skillgate status --cwd /path/to/project

# Search skills and in-scope MCPs
uv run skillgate search "supabase rls postgres" --cwd /path/to/project

# Progressive MCP inspection & shell-pipeable execution (Arch & Windows)
uv run skillgate tools rea --cwd /path/to/re-project --query decompile
uv run skillgate schema rea procedure_pseudo_code --cwd /path/to/re-project
uv run skillgate call rea binary_overview --cwd /path/to/re-project --raw | head -n 40
uv run skillgate resources some_server --cwd /path/to/project
uv run skillgate read-resource some_server dummy://info/readme --raw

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

And keep only `skill/skillgate/SKILL.md` and `skill/use/SKILL.md` in your active `skills/` folder.

## Testing

```bash
uv run pytest -v
```
