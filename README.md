# skillgate

**Cross-harness lazy gateway for Agent Skills and Model Context Protocol (MCP) servers.**

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/protocol-MCP%201.9%2B-green.svg)](https://modelcontextprotocol.io/)
[![SQLite FTS5](https://img.shields.io/badge/search-SQLite%20FTS5%20%2F%20BM25-lightgrey.svg)](https://www.sqlite.org/fts5.html)
[![License: MIT](https://img.shields.io/badge/license-MIT-yellow.svg)](LICENSE)

`skillgate` replaces upfront skill-catalog and MCP-schema injection with a single lightweight gateway (`skillgate_mcp`) backed by SQLite FTS5/BM25 search, progressive tool-schema disclosure, spill-to-file output protection, and automatic `cwd`-based project MCP resolution across all major coding-agent harnesses.

---

## Why `skillgate`?

1. **Eliminates startup context bloat and catalog truncation:** Loading 100–500+ skill descriptions and eager MCP tool schemas into every prompt wastes context, hits harness catalog limits (e.g. 50 KB), and crowds smaller 32K-context models. With `skillgate`, harnesses attach **only `skillgate` directly** (1 MCP server, 9 tools) and keep only `skillgate` + `use` (`/use <skill>`) active at startup while all domain skills and downstream MCPs load lazily on demand.
2. **Progressive MCP tool disclosure (`menu -> schema -> call`):** Instead of serializing full JSON schemas for every tool on a 200-tool server upfront, `list_mcp_tools` returns compact `name` + 1-line summaries by default, and `get_mcp_tool_schema` fetches `inputSchema` only for the tools you select.
3. **Output and skill size guards:** Oversized `call_mcp_tool` and `read_mcp_resource` payloads (`>12,000` chars) automatically spill to disk with a head/tail preview (`saved_path`) for `grep`/`head`/`jq` inspection. Large `SKILL.md` files (`>16,000` chars) truncate cleanly with a line-numbered Markdown heading TOC (`outline=True` for TOC-only).
4. **Project-scoped MCPs on global-only harnesses:** Resolves project-local `.mcp.json`, `.codex/config.toml`, `.zed/settings.json`, configured project roots, and mutually-exclusive engine/domain profiles from `cwd` (plus running editor detection on Windows) so global-only harnesses (Antigravity, DSH, Reasonix) get automatic project scoping.
5. **Safe installation, linting, and upstream updates:** `skillgate install` stages packages in a temp directory (never `-g`), auto-fixes duplicate YAML frontmatter keys that break strict parsers (`yaml.v3`), records repo provenance in `skill-sources.json`, and `skillgate update` syncs tracked skills from upstream git.

---

## Architecture

```text
  Harnesses (Claude Code / Codex / Antigravity / Zed / Kiro / Reasonix / DSH)
                                      │
                          stdio MCP (skillgate_mcp)
                                      │
        ┌─────────────────────────────┼─────────────────────────────┐
        ▼                             ▼                             ▼
  Skill Index & Guard         Scope Resolver (`cwd`)        Lazy McpProxyPool
  ───────────────────         ──────────────────────        ─────────────────
  • SQLite FTS5 + BM25        • .mcp.json                   • Connects on first call
  • domain_aliases            • .codex/config.toml          • Pooled stdio / HTTP
  • domain_defaults           • .zed/settings.json          • SQLite tool schema cache
  • 2-scope persistence       • Catalog profiles &          • Output spill-to-file guard
  • 16 KB SKILL.md guard        running-editor fallback       • MCP Resources support
```

---

## MCP Tools (`skillgate_mcp`)

| Tool | Behavior |
| :--- | :--- |
| `search_capabilities(query, cwd=None, kind="all", limit=8)` | FTS5 + BM25 search across indexed skills and in-scope MCP servers/tools; surfaces `default_for_domain` and active `persistent_skills`. |
| `load_skill(name, include_references=False, pin=False, persist=None, cwd=None, reason="", max_chars=16000, outline=False)` | Loads `SKILL.md` (with truncation + line-numbered TOC guard or `outline=True`), lists `references/` and `scripts/`, and optionally pins in session or persists (`"project"` / capped `"global"`). |
| `session_skills(action="list", name=None, scope="session", cwd=None, reason="")` | Lists, pins/unpins (in-memory session), or persists/unpersists (`project` per `cwd` or capped `global`) skills in `persistent-skills.json` without moving folders on disk. |
| `list_mcp_tools(server, cwd=None, query=None, include_schema=False, limit=50, offset=0, refresh=False)` | Returns compact `name` + 1-line summaries from SQLite cache (or lazily connects); pass `include_schema=True` for full schemas. |
| `get_mcp_tool_schema(server, tools, cwd=None, refresh=False)` | Returns full `inputSchema` definitions only for the requested tool name(s), with fuzzy suggestions on misses. |
| `call_mcp_tool(server, tool, arguments=None, cwd=None, max_chars=12000, save_to_file=False)` | Lazily connects and executes a tool; spills payloads exceeding `max_chars` to `~/.cache/skillgate/outputs/` and returns `saved_path` + `preview_head` / `preview_tail`. |
| `list_mcp_resources(server, cwd=None, query=None, limit=50)` | Lists exposed MCP resources and URI templates (gracefully handles tool-only servers). |
| `read_mcp_resource(server, uri, cwd=None, max_chars=12000, save_to_file=False)` | Reads an MCP resource URI with the same spill-to-file output guard. |
| `gateway_status(cwd=None)` | Reports indexed skill counts, cached tools, warm connections, session/persistent skills, spill directory, and resolved MCP scope. |

---

## Quickstart & CLI Reference

```bash
# Install dependencies
uv sync

# Initialize ~/.config/skillgate/config.json from a skills/catalog root
uv run skillgate init --root /path/to/skills-workspace

# Build SQLite FTS5 skill index
uv run skillgate index

# Validate YAML frontmatter across all skill directories (--fix removes duplicate keys)
uv run skillgate lint
uv run skillgate lint --fix

# Safely install a skill into skills-optional/ and record upstream provenance
uv run skillgate install owner/repo --skill my-skill

# Scan installed skills and pull updates for tracked upstream git repos
uv run skillgate update --dry-run
uv run skillgate update

# Inspect resolved MCP scope and search capabilities for any workspace
uv run skillgate status --cwd /path/to/project
uv run skillgate search "postgres rls" --cwd /path/to/project

# Progressive MCP inspection & pipeable shell execution (cross-platform, no FUSE required)
uv run skillgate tools my_server --cwd /path/to/project --query search
uv run skillgate schema my_server search_docs --cwd /path/to/project
uv run skillgate call my_server search_docs --cwd /path/to/project --args '{"q":"auth"}' --raw | head -n 40
uv run skillgate resources my_server --cwd /path/to/project
uv run skillgate read-resource my_server my://resource/uri --raw

# Run trigger-recall benchmark
uv run skillgate eval

# Start the FastMCP stdio server
uv run skillgate serve
```

---

## Configuration & Harness Wiring

### 1. Gateway Configuration (`~/.config/skillgate/config.json`)

See [`examples/config.example.json`](examples/config.example.json) and [`examples/mcp-catalog.example.json`](examples/mcp-catalog.example.json) for full templates, including optional `domain_aliases` and `domain_defaults` preference routing:

```json
{
  "platform": "linux",
  "db_path": "~/.cache/skillgate/index.db",
  "mcp_catalog_path": "~/skills-workspace/mcp-catalog.json",
  "skill_dirs": [
    { "path": "~/skills-workspace/skills", "status": "active" },
    { "path": "~/skills-workspace/skills-optional", "status": "optional" }
  ],
  "domain_defaults": {
    "ui_ux": {
      "skill": "my-design-system",
      "strong_triggers": ["website", "landing page", "ui ux"],
      "siblings": ["frontend-design", "shadcn"],
      "yield_keywords": ["shadcn"]
    }
  }
}
```

### 2. Wire `skillgate` Into Your Harnesses (Single-Gateway Pattern)

For lowest startup token usage (recommended), attach **only `skillgate`** directly in your harness MCP configuration (`~/.claude.json`, `~/.codex/config.toml`, `~/.gemini/config/mcp_config.json`, `~/.config/opencode/opencode.json` / `opencode.jsonc`, `~/.config/zed/settings.json`, etc.) and keep all other global and project MCPs inside `mcp-catalog.json` or per-repo `.mcp.json` files:

```json
{
  "mcpServers": {
    "skillgate": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/skillgate", "skillgate", "serve"]
    }
  }
}
```

Copy [`skill/skillgate/SKILL.md`](skill/skillgate/SKILL.md) and [`skill/use/SKILL.md`](skill/use/SKILL.md) into your active `skills/` directory.

| Harness | Native Project MCP Config | Auto-Scoped via `skillgate` (`cwd`) |
| :--- | :---: | :---: |
| **Claude Code** | `.mcp.json` | ✅ |
| **Codex CLI** | `.codex/config.toml` | ✅ |
| **OpenCode** | `opencode.json` / `opencode.jsonc` | ✅ |
| **Zed** | `.zed/settings.json` | ✅ |
| **Kiro** | `.mcp.json` | ✅ |
| **Antigravity (AGY)** | Global-only | ✅ |
| **DSH** | Global-only | ✅ |
| **Reasonix** | Global-only | ✅ |

---

## Development & Testing

```bash
uv run pytest -v
uv run skillgate eval
```

## License

[MIT](LICENSE)
