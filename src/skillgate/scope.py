"""Project-scope MCP resolution across all harnesses (including AGY, DSH, Reasonix)."""
from __future__ import annotations

import json
from pathlib import Path
import tomllib
from typing import Any

from .config import GatewayConfig, McpServerSpec, _parse_server_entry, load_catalog_data


def strip_jsonc(text: str) -> str:
    """Strip // and /* */ comments and trailing commas from JSONC."""
    clean: list[str] = []
    i = 0
    quoted = False
    n = len(text)
    while i < n:
        c = text[i]
        if quoted:
            clean.append(c)
            if c == "\\" and i + 1 < n:
                i += 1
                clean.append(text[i])
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted = True
            clean.append(c)
        elif text[i : i + 2] == "//":
            i = text.find("\n", i)
            if i == -1:
                break
            clean.append("\n")
        elif text[i : i + 2] == "/*":
            end = text.find("*/", i + 2)
            if end == -1:
                raise ValueError("Unterminated JSONC block comment")
            i = end + 1
        elif c == ",":
            j = i + 1
            while j < n and text[j].isspace():
                j += 1
            if j == n or text[j] not in "}]":
                clean.append(c)
        else:
            clean.append(c)
        i += 1
    return "".join(clean)


def _read_project_mcp_files(directory: Path) -> dict[str, McpServerSpec]:
    """Read .mcp.json, .codex/config.toml, and .zed/settings.json inside one directory."""
    found: dict[str, McpServerSpec] = {}

    mcp_json = directory / ".mcp.json"
    if mcp_json.is_file():
        try:
            data = json.loads(mcp_json.read_text(encoding="utf-8-sig"))
            for name, raw in (data.get("mcpServers") or {}).items():
                if isinstance(raw, dict):
                    spec = _parse_server_entry(name, raw, scope="project", source=str(mcp_json))
                    if spec:
                        found[name] = spec
        except (OSError, ValueError):
            pass

    codex_toml = directory / ".codex/config.toml"
    if codex_toml.is_file():
        try:
            data = tomllib.loads(codex_toml.read_text(encoding="utf-8"))
            for name, raw in (data.get("mcp_servers") or {}).items():
                if isinstance(raw, dict) and raw.get("enabled") is not False:
                    spec = _parse_server_entry(name, raw, scope="project", source=str(codex_toml))
                    if spec:
                        found.setdefault(name, spec)
        except (OSError, ValueError):
            pass

    zed_json = directory / ".zed/settings.json"
    if zed_json.is_file():
        try:
            data = json.loads(strip_jsonc(zed_json.read_text(encoding="utf-8-sig")))
            for name, raw in (data.get("context_servers") or {}).items():
                if isinstance(raw, dict):
                    spec = _parse_server_entry(name, raw, scope="project", source=str(zed_json))
                    if spec:
                        found.setdefault(name, spec)
        except (OSError, ValueError):
            pass

    return found


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def resolve_mcp_scope(
    config: GatewayConfig, cwd: str | Path | None = None
) -> tuple[Path | None, dict[str, McpServerSpec]]:
    """Resolve global + project-scoped MCP servers for a given cwd."""
    servers: dict[str, McpServerSpec] = dict(config.extra_global_servers)
    catalog, catalog_roots = load_catalog_data(config.mcp_catalog_path)

    platform_key = config.platform
    for name, entry in catalog.items():
        if not isinstance(entry, dict):
            continue
        raw = entry.get(platform_key)
        if isinstance(raw, dict):
            spec = _parse_server_entry(name, raw, scope="global", source=str(config.mcp_catalog_path))
            if spec:
                servers[name] = spec

    if not cwd:
        return None, servers

    raw_cwd = Path(cwd).expanduser()
    resolved_cwd = raw_cwd.resolve() if raw_cwd.exists() else raw_cwd
    if resolved_cwd.is_file():
        resolved_cwd = resolved_cwd.parent

    detected_root: Path | None = None
    all_roots = [r.resolve() if r.exists() else r for r in (*catalog_roots, *config.extra_project_roots)]
    project_key = f"{platform_key}_project"

    for root in all_roots:
        if _is_within(resolved_cwd, root):
            detected_root = root
            for name, entry in catalog.items():
                if not isinstance(entry, dict):
                    continue
                raw = entry.get(project_key)
                if isinstance(raw, dict):
                    spec = _parse_server_entry(
                        name, raw, scope="project", source=f"catalog:{project_key}@{root}"
                    )
                    if spec:
                        servers[name] = spec

    # Walk ancestors from cwd up to (excluding) home directory / filesystem root.
    home_resolved = Path.home().resolve()
    ancestors: list[Path] = []
    cur = resolved_cwd
    while True:
        if cur == home_resolved:
            break
        ancestors.append(cur)
        if cur.parent == cur:
            break
        cur = cur.parent

    # Apply farthest-to-closest so closer project configs override parent ones.
    for directory in reversed(ancestors):
        local_specs = _read_project_mcp_files(directory)
        if local_specs:
            detected_root = directory
            servers.update(local_specs)

    return detected_root, servers
