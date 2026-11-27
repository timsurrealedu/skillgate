"""Project-scope and mutually-exclusive engine/domain MCP resolution across all harnesses."""
from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
import subprocess
import time
import tomllib
from typing import Callable

from .config import GatewayConfig, McpServerSpec, _parse_server_entry, load_catalog_bundle

DEFAULT_PROFILES: dict[str, list[str]] = {
    "unreal": ["unreal"],
    "unity": ["unity"],
    "roblox": ["Roblox_Studio"],
    "blender3d": ["blender", "tripo"],
    "mobile": ["mobile-mcp"],
    "re": ["rea", "ghidra", "ida"],
    "creative": ["scenario", "magnific"],
}

_PROCESS_PROFILE_MAP: dict[str, str] = {
    "unrealeditor.exe": "unreal",
    "ue4editor.exe": "unreal",
    "unity.exe": "unity",
    "robloxstudiobeta.exe": "roblox",
    "blender.exe": "blender3d",
}

_PROC_CACHE: tuple[float, set[str]] = (0.0, set())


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


def _windows_running_processes() -> set[str]:
    global _PROC_CACHE
    now = time.monotonic()
    if now - _PROC_CACHE[0] < 10.0:
        return _PROC_CACHE[1]
    procs: set[str] = set()
    if os.name == "nt":
        try:
            out = subprocess.check_output(
                ["tasklist", "/FO", "CSV", "/NH"],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=3,
            )
            for row in csv.reader(io.StringIO(out)):
                if row:
                    procs.add(row[0].strip().lower())
        except Exception:
            pass
    _PROC_CACHE = (now, procs)
    return procs


def _has_any_glob(directory: Path, pattern: str) -> bool:
    try:
        return any(directory.glob(pattern))
    except OSError:
        return False


def _walk_ancestors_bounded(start: Path) -> list[Path]:
    home_resolved = Path.home().resolve()
    ancestors: list[Path] = []
    cur = start
    while True:
        if cur == home_resolved:
            break
        ancestors.append(cur)
        if cur.parent == cur:
            break
        cur = cur.parent
    return ancestors


def detect_active_profiles(
    resolved_cwd: Path | None,
    platform: str,
    re_roots: list[Path],
    process_detector: Callable[[], set[str]] | None = None,
) -> tuple[list[str], Path | None]:
    """Detect active mutually-exclusive engine + additive domain profiles for cwd."""
    profiles: list[str] = []
    detected_root: Path | None = None

    if resolved_cwd is not None:
        # 1. RE / Security roots win over any nested game assets inside ReverseEngineer.
        for root in re_roots:
            if _is_within(resolved_cwd, root):
                return ["re"], root

        ancestors = _walk_ancestors_bounded(resolved_cwd)
        engine: str | None = None

        # 2. Exclusive engine detection (Unity > Roblox > Unreal) walking closest ancestor first.
        for d in ancestors:
            if (d / "ProjectSettings/ProjectVersion.txt").is_file() or (
                d / "Unity/ProjectSettings/ProjectVersion.txt"
            ).is_file():
                engine = "unity"
                detected_root = d
                break
            if (
                (d / "default.project.json").is_file()
                or _has_any_glob(d, "*.rbxl")
                or _has_any_glob(d, "*.rbxlx")
                or d.name.lower() == "roblox"
            ):
                engine = "roblox"
                detected_root = d
                break
            if _has_any_glob(d, "*.uproject"):
                engine = "unreal"
                detected_root = d
                break

        if engine:
            profiles.append(engine)

        # 3. Additive domain markers (Blender 3D, Mobile).
        for d in ancestors:
            if "blender3d" not in profiles and (
                _has_any_glob(d, "*.blend") or _has_any_glob(d, "*/*.blend")
            ):
                profiles.append("blender3d")
                detected_root = detected_root or d
            if "mobile" not in profiles and (
                (d / "android/app/src/main/AndroidManifest.xml").is_file()
                or (d / "AndroidManifest.xml").is_file()
                or (d / "capacitor.config.ts").is_file()
                or (d / "capacitor.config.json").is_file()
            ):
                profiles.append("mobile")
                detected_root = detected_root or d

    # 4. Windows running-editor fallback when cwd had no engine marker.
    if platform == "windows" and not any(p in ("re", "unity", "roblox", "unreal") for p in profiles):
        detector = process_detector or _windows_running_processes
        running = {p.lower() for p in detector()}
        proc_engines = [
            prof for proc_name, prof in _PROCESS_PROFILE_MAP.items() if proc_name in running
        ]
        # Mutually exclusive across engines (keep blender3d if paired with one engine).
        engines_only = [p for p in proc_engines if p in ("unreal", "unity", "roblox")]
        if len(engines_only) == 1:
            profiles.append(engines_only[0])
        elif engines_only:
            # Deterministic priority if multiple editors happen to be open.
            for preferred in ("unity", "roblox", "unreal"):
                if preferred in engines_only:
                    profiles.append(preferred)
                    break
        if "blender3d" in proc_engines and "blender3d" not in profiles:
            profiles.append("blender3d")

    return profiles, detected_root


def resolve_mcp_scope_detailed(
    config: GatewayConfig,
    cwd: str | Path | None = None,
    process_detector: Callable[[], set[str]] | None = None,
) -> tuple[Path | None, list[str], dict[str, McpServerSpec]]:
    """Resolve global + active-profile + project-file MCP servers for a given cwd."""
    servers: dict[str, McpServerSpec] = dict(config.extra_global_servers)
    catalog, catalog_roots, catalog_profiles = load_catalog_bundle(
        config.mcp_catalog_path, platform=config.platform
    )
    profile_map = catalog_profiles or DEFAULT_PROFILES

    platform_key = config.platform
    for name, entry in catalog.items():
        if not isinstance(entry, dict):
            continue
        raw = entry.get(platform_key)
        if isinstance(raw, dict):
            spec = _parse_server_entry(name, raw, scope="global", source=str(config.mcp_catalog_path))
            if spec:
                servers[name] = spec

    resolved_cwd: Path | None = None
    if cwd:
        raw_cwd = Path(cwd).expanduser()
        resolved_cwd = raw_cwd.resolve() if raw_cwd.exists() else raw_cwd
        if resolved_cwd.is_file():
            resolved_cwd = resolved_cwd.parent

    re_roots = [r.resolve() if r.exists() else r for r in (*catalog_roots, *config.extra_project_roots)]
    active_profiles, detected_root = detect_active_profiles(
        resolved_cwd, platform_key, re_roots, process_detector=process_detector
    )

    project_key = f"{platform_key}_project"
    for prof in active_profiles:
        for srv_name in profile_map.get(prof, ()):
            entry = catalog.get(srv_name)
            if not isinstance(entry, dict):
                continue
            raw = entry.get(project_key)
            if isinstance(raw, dict):
                src_label = str(detected_root) if detected_root else "running-process"
                spec = _parse_server_entry(
                    srv_name, raw, scope="project", source=f"profile:{prof}@{src_label}"
                )
                if spec:
                    servers[srv_name] = spec

    if resolved_cwd is not None:
        ancestors = _walk_ancestors_bounded(resolved_cwd)
        for directory in reversed(ancestors):
            local_specs = _read_project_mcp_files(directory)
            if local_specs:
                detected_root = directory
                servers.update(local_specs)

    return detected_root, active_profiles, servers


def resolve_mcp_scope(
    config: GatewayConfig,
    cwd: str | Path | None = None,
    process_detector: Callable[[], set[str]] | None = None,
) -> tuple[Path | None, dict[str, McpServerSpec]]:
    """Resolve global + project-scoped MCP servers for a given cwd."""
    detected_root, _, servers = resolve_mcp_scope_detailed(
        config, cwd=cwd, process_detector=process_detector
    )
    return detected_root, servers
