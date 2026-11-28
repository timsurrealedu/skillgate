# skillgate

Cross-harness unified **Skill + MCP Lazy Gateway** with SQLite FTS5/BM25 routing and automatic project-scoped MCP resolution.

## Why `skillgate`?

1. **Solves the 500+ skill context-bloat & catalog-truncation problem:** Instead of injecting dozens or hundreds of skill descriptions into every prompt, agents attach one tiny `skillgate` meta-skill + one 5-tool MCP server and dynamically discover and load `SKILL.md` files on demand.
2. **Fixes project-scoped MCPs for global-only harnesses (Antigravity / AGY, DSH, Reasonix):** Harnesses like Claude Code, Codex CLI, Zed, and Kiro read project-local MCP configs natively, while Antigravity, DSH, and Reasonix only load global MCP configs. `skillgate` resolves project-scoped MCPs from `.mcp.json`, `.codex/config.toml`, `.zed/settings.json`, catalog `arch_project_roots` / `windows_project_roots`, and mutually-exclusive game-engine / domain profiles (`unreal`, `unity`, `roblox`, `blender3d`, `mobile`, `re`) from workspace markers (plus running editor processes on Windows), then lazily connects and proxies tool calls only when needed.
3. **Guards against corrupt skill frontmatter breaking agent harnesses:** Antigravity and strict Go `yaml.v3` unmarshalers reject customizations when `SKILL.md` frontmatter contains duplicate mapping keys or invalid YAML syntax. `skillgate` strictly validates and auto-fixes duplicate keys during `skillgate install` and via `skillgate lint --fix` so broken skills never break your agent environments.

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

# Lint and validate skill YAML frontmatter across all skill directories (detects duplicate keys)
uv run skillgate lint

# Auto-fix duplicate keys in frontmatter
uv run skillgate lint --fix

# Safely install a new skill (stages without -g, validates frontmatter, copies to skills-optional/, updates INDEX.md, reindexes)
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

## Automatic Engine & Domain MCP Profiles

Keep your global harness configs lean (only core everyday MCPs + `skillgate`) and put heavy engine, 3D, mobile, and reverse-engineering MCPs under `windows_project` / `arch_project` with a `"profiles"` map (see [`examples/mcp-catalog.example.json`](examples/mcp-catalog.example.json)).

### Detection Precedence (`cwd` + Running Editor Fallback)

When `search_capabilities`, `list_mcp_tools`, `call_mcp_tool`, or `gateway_status` runs with `cwd`:

1. **RE / Security roots** (`arch_project_roots` / `windows_project_roots`) → `re` profile (`rea`, `ghidra`, `ida`) — overrides nested game assets.
2. **Unity** (`ProjectSettings/ProjectVersion.txt`) → `unity` *(exclusive of Unreal/Roblox)*.
3. **Roblox** (`default.project.json`, `*.rbxl*`, or `Roblox/`) → `roblox` (`Roblox_Studio`, *exclusive of Unreal/Unity*).
4. **Unreal** (`*.uproject`) → `unreal` (`unreal`, *exclusive of Roblox/Unity*).
5. **Additive domain markers:** `*.blend` → `blender3d` (`blender`, `tripo`); `AndroidManifest.xml` / `capacitor.config.*` → `mobile` (`mobile-mcp`).
6. **Windows running-editor fallback** *(when `cwd` has no engine marker):* checks running processes (`UnrealEditor.exe`, `Unity.exe`, `RobloxStudioBeta.exe`, `blender.exe`) to auto-enable the active editor.

### Cross-Harness Project-Scope Support

| Harness | Native Project MCP Files | Auto-Scoped via `skillgate` (`cwd`) |
| :--- | :---: | :---: |
| **Claude Code** | `.mcp.json` | ✅ |
| **Codex CLI** | `.codex/config.toml` | ✅ |
| **Zed** | `.zed/settings.json` | ✅ |
| **Kiro** | `.mcp.json` | ✅ |
| **Antigravity (AGY)** | Global-only | ✅ |
| **DSH** | Global-only | ✅ |
| **Reasonix** | Global-only | ✅ |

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
