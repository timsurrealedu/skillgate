"""Configuration and MCP catalog loading for skillgate."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class McpServerSpec:
    """Resolved connection configuration for a downstream MCP server."""

    name: str
    scope: str  # "global" | "project"
    source: str
    command: str | None = None
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None

    @property
    def transport(self) -> str:
        return "http" if self.url else "stdio"

    def fingerprint(self) -> str:
        return json.dumps(
            {
                "command": self.command,
                "args": list(self.args),
                "env": self.env,
                "url": self.url,
            },
            sort_keys=True,
        )


@dataclass(frozen=True)
class SkillDirSpec:
    """A directory tree containing skill folders with SKILL.md."""

    path: Path
    status: str = "active"


@dataclass
class GatewayConfig:
    """Top-level configuration loaded from config.json or environment."""

    skill_dirs: list[SkillDirSpec] = field(default_factory=list)
    mcp_catalog_path: Path | None = None
    db_path: Path = field(default_factory=lambda: Path.home() / ".cache/skillgate/index.db")
    platform: str = field(default_factory=lambda: "windows" if os.name == "nt" else "arch")
    extra_project_roots: list[Path] = field(default_factory=list)
    extra_global_servers: dict[str, McpServerSpec] = field(default_factory=dict)
    domain_aliases: dict[str, str] = field(default_factory=dict)
    domain_defaults: dict[str, dict[str, Any]] = field(default_factory=dict)


def default_config_path() -> Path:
    env_path = os.environ.get("SKILLGATE_CONFIG")
    if env_path:
        return Path(env_path).expanduser()
    return Path.home() / ".config/skillgate/config.json"


def _parse_server_entry(name: str, raw: dict[str, Any], scope: str, source: str) -> McpServerSpec | None:
    if name == "skillgate":
        return None
    url = raw.get("url") or raw.get("serverUrl")
    command = raw.get("command")
    if not url and not command:
        return None
    args = tuple(str(a) for a in raw.get("args", ()))
    env = {str(k): str(v) for k, v in (raw.get("env") or {}).items()}
    return McpServerSpec(
        name=name,
        scope=scope,
        source=source,
        command=str(command) if command else None,
        args=args,
        env=env,
        url=str(url) if url else None,
    )


def load_config(config_path: Path | None = None) -> GatewayConfig:
    """Load GatewayConfig from JSON file if present, otherwise return portable defaults."""
    path = config_path or default_config_path()
    cfg = GatewayConfig()
    if not path.is_file():
        return cfg

    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if raw.get("platform"):
        cfg.platform = str(raw["platform"])
    if raw.get("db_path"):
        cfg.db_path = Path(str(raw["db_path"])).expanduser()
    if raw.get("mcp_catalog_path"):
        cfg.mcp_catalog_path = Path(str(raw["mcp_catalog_path"])).expanduser()

    for entry in raw.get("skill_dirs", []):
        if isinstance(entry, str):
            cfg.skill_dirs.append(SkillDirSpec(path=Path(entry).expanduser(), status="active"))
        elif isinstance(entry, dict) and entry.get("path"):
            cfg.skill_dirs.append(
                SkillDirSpec(
                    path=Path(str(entry["path"])).expanduser(),
                    status=str(entry.get("status", "active")),
                )
            )

    for root in raw.get("extra_project_roots", []):
        cfg.extra_project_roots.append(Path(str(root)).expanduser())

    for name, srv in (raw.get("extra_global_servers") or {}).items():
        if isinstance(srv, dict):
            spec = _parse_server_entry(name, srv, scope="global", source=str(path))
            if spec:
                cfg.extra_global_servers[name] = spec

    if isinstance(raw.get("domain_aliases"), dict):
        cfg.domain_aliases = {str(k): str(v) for k, v in raw["domain_aliases"].items()}

    if isinstance(raw.get("domain_defaults"), dict):
        for dom, entry in raw["domain_defaults"].items():
            if entry is None or isinstance(entry, dict):
                cfg.domain_defaults[str(dom)] = dict(entry) if isinstance(entry, dict) else {"enabled": False}

    return cfg


def load_catalog_bundle(
    catalog_path: Path | None, platform: str | None = None
) -> tuple[dict[str, dict[str, Any]], list[Path], dict[str, list[str]]]:
    """Return (servers, project_roots, profiles) from mcp-catalog.json."""
    if not catalog_path or not catalog_path.is_file():
        return {}, [], {}
    data = json.loads(catalog_path.read_text(encoding="utf-8-sig"))
    servers = data.get("servers", {})
    raw_roots: list[str] = []
    if platform and isinstance(data.get(f"{platform}_project_roots"), list):
        raw_roots.extend(str(p) for p in data[f"{platform}_project_roots"])
    else:
        for key in ("arch_project_roots", "windows_project_roots"):
            if isinstance(data.get(key), list):
                raw_roots.extend(str(p) for p in data[key])
    roots = [Path(p).expanduser() for p in raw_roots]
    raw_profiles = data.get("profiles", {})
    profiles = (
        {
            str(k): [str(s) for s in v]
            for k, v in raw_profiles.items()
            if isinstance(v, list)
        }
        if isinstance(raw_profiles, dict)
        else {}
    )
    return (servers if isinstance(servers, dict) else {}), roots, profiles


def load_catalog_data(catalog_path: Path | None) -> tuple[dict[str, dict[str, Any]], list[Path]]:
    """Return raw servers mapping and configured project_roots from mcp-catalog.json."""
    servers, roots, _ = load_catalog_bundle(catalog_path)
    return servers, roots


def save_config(cfg: GatewayConfig, config_path: Path | None = None) -> Path:
    """Persist GatewayConfig cleanly to JSON."""
    path = config_path or default_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "platform": cfg.platform,
        "db_path": str(cfg.db_path),
        "mcp_catalog_path": str(cfg.mcp_catalog_path) if cfg.mcp_catalog_path else None,
        "skill_dirs": [{"path": str(s.path), "status": s.status} for s in cfg.skill_dirs],
        "extra_project_roots": [str(p) for p in cfg.extra_project_roots],
    }
    if cfg.domain_aliases:
        payload["domain_aliases"] = cfg.domain_aliases
    if cfg.domain_defaults:
        payload["domain_defaults"] = cfg.domain_defaults
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path
