"""Cross-OS 2-scope skill persistence (project-scoped by cwd + capped global)."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any

from .config import GatewayConfig

MAX_GLOBAL_PERSISTENT = 3
_PROJECTS_MARKER_RE = re.compile(r"/workspace/(projects/.*)$", re.I)


def persistent_skills_path(cfg: GatewayConfig) -> Path:
    """Return path to persistent-skills.json (next to skill_dirs for Syncthing, or db_path fallback)."""
    if cfg.skill_dirs:
        return cfg.skill_dirs[0].path.parent / "persistent-skills.json"
    return cfg.db_path.parent / "persistent-skills.json"


def normalize_project_key(cwd: str | Path) -> str:
    """Normalize a workspace path into a cross-OS canonical key when inside Workspace/Projects/."""
    raw_str = str(cwd).strip()
    p = Path(raw_str).expanduser()
    if p.exists():
        p = p.resolve()
        if p.is_file():
            p = p.parent
    posix = str(p).replace("\\", "/").rstrip("/")
    # Strip Windows drive letter only when matching Workspace/Projects/
    m = _PROJECTS_MARKER_RE.search(posix)
    if m:
        return m.group(1)
    return posix or "/"


def _default_data() -> dict[str, Any]:
    return {
        "version": 1,
        "max_global": MAX_GLOBAL_PERSISTENT,
        "global": [],
        "projects": {},
    }


def load_persistent_skills(cfg: GatewayConfig) -> dict[str, Any]:
    path = persistent_skills_path(cfg)
    if not path.is_file():
        return _default_data()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            return {
                "version": int(data.get("version") or 1),
                "max_global": int(data.get("max_global") or MAX_GLOBAL_PERSISTENT),
                "global": list(data.get("global") or []),
                "projects": dict(data.get("projects") or {}),
            }
    except (OSError, ValueError):
        pass
    return _default_data()


def _save_persistent_skills(cfg: GatewayConfig, data: dict[str, Any]) -> Path:
    path = persistent_skills_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _ancestor_keys(key: str) -> list[str]:
    """Return [key, parent, ...] stopping at 'Projects' or root."""
    parts = [p for p in key.split("/") if p]
    is_abs = key.startswith("/")
    out: list[str] = []
    for end in range(len(parts), 0, -1):
        cand = ("/" if is_abs else "") + "/".join(parts[:end])
        out.append(cand)
        if parts[end - 1].lower() == "projects":
            break
    return out


def get_active_persistent_skills(
    cfg: GatewayConfig, cwd: str | Path | None = None
) -> dict[str, list[dict[str, Any]]]:
    """Return {'global': [...], 'project': [...]} active for cwd."""
    data = load_persistent_skills(cfg)
    global_items = [dict(item) for item in data.get("global", []) if isinstance(item, dict)]
    project_items: list[dict[str, Any]] = []
    seen_names: set[str] = set()

    if cwd:
        key = normalize_project_key(cwd)
        projects_map = data.get("projects") or {}
        for cand in _ancestor_keys(key):
            for item in projects_map.get(cand) or []:
                if isinstance(item, dict) and item.get("name") not in seen_names:
                    seen_names.add(str(item["name"]))
                    entry = dict(item)
                    entry.setdefault("project_key", cand)
                    project_items.append(entry)

    return {"global": global_items, "project": project_items}


def _upsert_entry(entries: list[dict[str, Any]], name: str, reason: str) -> list[dict[str, Any]]:
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = [dict(e) for e in entries if isinstance(e, dict) and e.get("name") != name]
    out.append({"name": name, "reason": reason, "pinned_at": now_iso})
    return out


def persist_skill(
    cfg: GatewayConfig,
    name: str,
    *,
    scope: str,
    cwd: str | Path | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Persist a skill either globally (capped) or scoped to a project cwd."""
    norm_scope = (scope or "").strip().lower()
    if norm_scope not in ("global", "project"):
        raise ValueError(f"Unsupported persist scope {scope!r}. Use 'project' or 'global'.")

    data = load_persistent_skills(cfg)
    if norm_scope == "global":
        max_global = int(data.get("max_global") or MAX_GLOBAL_PERSISTENT)
        existing = [e for e in data.get("global", []) if isinstance(e, dict)]
        already = any(e.get("name") == name for e in existing)
        if not already and len(existing) >= max_global:
            names = [e.get("name") for e in existing]
            raise ValueError(
                f"Global persistent skill cap ({max_global}) reached: {names}. "
                "Unpersist one first or use scope='project'."
            )
        data["global"] = _upsert_entry(existing, name, reason)
        _save_persistent_skills(cfg, data)
        return {
            "scope": "global",
            "key": "global",
            "persistent_skills": get_active_persistent_skills(cfg, cwd),
        }

    if not cwd:
        raise ValueError("Parameter 'cwd' is required when persisting with scope='project'.")
    key = normalize_project_key(cwd)
    projects = data.setdefault("projects", {})
    projects[key] = _upsert_entry(projects.get(key) or [], name, reason)
    _save_persistent_skills(cfg, data)
    return {
        "scope": "project",
        "key": key,
        "persistent_skills": get_active_persistent_skills(cfg, cwd),
    }


def unpersist_skill(
    cfg: GatewayConfig,
    name: str,
    *,
    scope: str = "all",
    cwd: str | Path | None = None,
) -> dict[str, Any]:
    """Remove a skill from global, matching project, or both persistence scopes."""
    norm_scope = (scope or "all").strip().lower()
    if norm_scope not in ("all", "global", "project"):
        raise ValueError(f"Unsupported unpersist scope {scope!r}. Use 'project', 'global', or 'all'.")

    data = load_persistent_skills(cfg)
    removed = False

    if norm_scope in ("all", "global"):
        before = len(data.get("global", []))
        data["global"] = [
            e for e in data.get("global", []) if isinstance(e, dict) and e.get("name") != name
        ]
        if len(data["global"]) != before:
            removed = True

    if norm_scope in ("all", "project") and cwd:
        key = normalize_project_key(cwd)
        projects = data.get("projects") or {}
        for cand in _ancestor_keys(key):
            if cand in projects:
                before = len(projects[cand])
                kept = [
                    e for e in projects[cand] if isinstance(e, dict) and e.get("name") != name
                ]
                if len(kept) != before:
                    removed = True
                if kept:
                    projects[cand] = kept
                else:
                    del projects[cand]

    if removed:
        _save_persistent_skills(cfg, data)

    return {
        "removed": removed,
        "persistent_skills": get_active_persistent_skills(cfg, cwd),
    }
