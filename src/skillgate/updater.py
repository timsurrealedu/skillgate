"""Skill provenance tracking and upstream git updater across skill_dirs."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Sequence

from .config import GatewayConfig
from .index import SkillGateIndex
from .validator import fix_skill_frontmatter, validate_skill_file

_GITHUB_HTTPS_RE = re.compile(r"^(?:https?://)?github\.com/([^/\s]+/[^/\s#?]+?)(?:\.git)?/?$")
_GITHUB_SSH_RE = re.compile(r"^git@github\.com:([^/\s]+/[^/\s]+?)(?:\.git)?$")
_OWNER_REPO_RE = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$")
_PARENS_SKIP_RE = re.compile(r"\([^)]*skipped[^)]*\)", re.I)
_BACKTICK_RE = re.compile(r"`([^`]+)`")


def sources_manifest_path(cfg: GatewayConfig) -> Path:
    """Return path to skill-sources.json next to skill_dirs (or db_path fallback)."""
    if cfg.skill_dirs:
        return cfg.skill_dirs[0].path.parent / "skill-sources.json"
    return cfg.db_path.parent / "skill-sources.json"


def normalize_github_repo(source: str) -> tuple[str, str] | None:
    """Normalize owner/repo or GitHub URL to (canonical_source, clone_url)."""
    raw = (source or "").strip()
    if not raw:
        return None
    for pat in (_GITHUB_HTTPS_RE, _GITHUB_SSH_RE, _OWNER_REPO_RE):
        m = pat.match(raw)
        if m:
            slug = m.group(1)
            return slug, f"https://github.com/{slug}.git"
    if raw.startswith("file://") or (raw.startswith(("http://", "https://")) and raw.endswith(".git")):
        return raw, raw
    return None


def _load_manifest(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"version": 1, "skills": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and isinstance(data.get("skills"), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"version": 1, "skills": {}}


def _save_manifest(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def record_installed_sources(
    cfg: GatewayConfig,
    source: str,
    skill_names: Sequence[str],
    commit: str | None = None,
) -> Path:
    """Record upstream repo provenance for installed/updated skills in skill-sources.json."""
    manifest_path = sources_manifest_path(cfg)
    data = _load_manifest(manifest_path)
    norm = normalize_github_repo(source)
    canonical, url = norm if norm else (source, source)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    skills_map = data.setdefault("skills", {})

    for name in skill_names:
        entry = dict(skills_map.get(name) or {})
        entry["source"] = canonical
        entry["sourceUrl"] = url
        entry["updatedAt"] = now_iso
        if commit:
            entry["commit"] = commit
        skills_map[name] = entry

    _save_manifest(manifest_path, data)
    return manifest_path


def load_lockfile_provenance(lock_path: Path) -> dict[str, dict[str, str]]:
    """Load skill provenance from ~/.agents/.skill-lock.json if present."""
    if not lock_path.is_file():
        return {}
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    raw_skills = data.get("skills")
    if not isinstance(raw_skills, dict):
        return {}
    out: dict[str, dict[str, str]] = {}
    for name, meta in raw_skills.items():
        if not isinstance(meta, dict):
            continue
        src = str(meta.get("source") or meta.get("sourceUrl") or "").strip()
        norm = normalize_github_repo(src)
        if not norm:
            continue
        canonical, url = norm
        entry: dict[str, str] = {"source": canonical, "sourceUrl": url}
        if meta.get("skillPath"):
            entry["skillPath"] = str(meta["skillPath"])
        out[name] = entry
    return out


def parse_status_md_provenance(status_md: Path) -> dict[str, dict[str, str]]:
    """Parse repo -> skill mappings from an optional STATUS.md provenance log, excluding skipped collisions."""
    if not status_md.is_file():
        return {}
    out: dict[str, dict[str, str]] = {}
    for raw_line in status_md.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = _PARENS_SKIP_RE.sub("", raw_line)
        stripped = line.lstrip()
        if not stripped.startswith("- "):
            continue

        # Pattern 1: `- `owner/repo` (N): `s1`, `s2`, ...` or `- `owner/repo`: `s1`, `s2``
        m_colon = re.search(r"`([^`]+/[^`]+)`(?:\s*\(\d+\))?:\s*(.+)$", line)
        if m_colon:
            norm = normalize_github_repo(m_colon.group(1))
            if norm:
                canonical, url = norm
                for tok in _BACKTICK_RE.findall(m_colon.group(2)):
                    if "/" not in tok and " " not in tok and not tok.startswith("."):
                        out.setdefault(tok, {"source": canonical, "sourceUrl": url})
            continue

        # Pattern 2: inline `- ... `owner/repo` (`skill1`, `skill2`) ...`
        for m_inline in re.finditer(r"`([^`]+/[^`]+)`\s*\(([^)]+)\)", line):
            norm = normalize_github_repo(m_inline.group(1))
            if not norm:
                continue
            canonical, url = norm
            for tok in _BACKTICK_RE.findall(m_inline.group(2)):
                if "/" not in tok and " " not in tok and not tok.startswith("."):
                    out.setdefault(tok, {"source": canonical, "sourceUrl": url})
    return out


def discover_installed_skills(cfg: GatewayConfig) -> dict[str, tuple[str, Path]]:
    """Return {skill_name: (status, skill_dir)} across all configured skill_dirs."""
    found: dict[str, tuple[str, Path]] = {}
    for spec in cfg.skill_dirs:
        if not spec.path.is_dir():
            continue
        for entry in sorted(spec.path.iterdir()):
            if entry.name.startswith(".") or not entry.is_dir():
                continue
            if (entry / "SKILL.md").is_file() and entry.name not in found:
                found[entry.name] = (spec.status, entry)
    return found


def _dir_digest(directory: Path) -> str:
    """Compute a deterministic SHA-256 digest of all files in directory (ignoring .git)."""
    h = hashlib.sha256()
    files: list[Path] = []
    for root, dirs, filenames in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for fn in sorted(filenames):
            files.append(Path(root) / fn)
    for fp in sorted(files, key=lambda p: p.relative_to(directory).as_posix()):
        rel = fp.relative_to(directory).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(fp.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def _find_skill_in_clone(
    clone_dir: Path,
    skill_name: str,
    skill_path_hint: str | None = None,
) -> Path | None:
    """Locate the directory containing SKILL.md for `skill_name` inside a cloned repo."""
    if skill_path_hint:
        hinted = clone_dir / skill_path_hint
        if hinted.is_file():
            return hinted.parent

    for rel in (
        Path(skill_name) / "SKILL.md",
        Path("skills") / skill_name / "SKILL.md",
        Path(".agents/skills") / skill_name / "SKILL.md",
        Path(".claude/skills") / skill_name / "SKILL.md",
    ):
        cand = clone_dir / rel
        if cand.is_file():
            return cand.parent

    for root, dirs, filenames in os.walk(clone_dir):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "node_modules"))
        if "SKILL.md" not in filenames:
            continue
        skill_md = Path(root) / "SKILL.md"
        if Path(root).name == skill_name:
            return Path(root)
        _, fm = validate_skill_file(skill_md)
        if isinstance(fm, dict) and str(fm.get("name") or "").strip() == skill_name:
            return Path(root)
    return None


def _copy_skill_tree(src: Path, dst: Path) -> None:
    shutil.copytree(
        src,
        dst,
        symlinks=False,
        ignore=shutil.ignore_patterns(".git"),
    )


def update_all_skills(
    cfg: GatewayConfig,
    *,
    lock_path: Path | None = None,
    status_md: Path | None = None,
    dry_run: bool = False,
    only_skills: Sequence[str] | None = None,
    runner: Callable[..., Any] = subprocess.run,
    update_toggle_index: bool = True,
) -> dict[str, Any]:
    """Scan all installed skills, git-pull .git repos, and update tracked skills from upstream."""
    installed = discover_installed_skills(cfg)
    if only_skills:
        wanted = set(only_skills)
        installed = {k: v for k, v in installed.items() if k in wanted}

    manifest_path = sources_manifest_path(cfg)
    manifest = _load_manifest(manifest_path)
    manifest_skills: dict[str, Any] = manifest.setdefault("skills", {})

    effective_lock = lock_path or (Path.home() / ".agents/.skill-lock.json")
    effective_status = status_md or (
        (cfg.skill_dirs[0].path.parent / "STATUS.md") if cfg.skill_dirs else Path("STATUS.md")
    )

    lock_prov = load_lockfile_provenance(effective_lock)
    status_prov = parse_status_md_provenance(effective_status)

    git_pulled: list[dict[str, str]] = []
    updated: list[dict[str, str]] = []
    unchanged: list[str] = []
    not_found_in_repo: list[dict[str, str]] = []
    validation_failed: list[dict[str, Any]] = []
    failed_repos: list[dict[str, str]] = []

    non_git_skills: dict[str, tuple[str, Path]] = {}
    for name, (status, skill_dir) in installed.items():
        if (skill_dir / ".git").exists():
            if dry_run:
                git_pulled.append({"name": name, "path": str(skill_dir), "status": "would_pull"})
                continue
            try:
                proc = runner(
                    ["git", "-C", str(skill_dir), "pull", "--ff-only"],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=True,
                )
                out_msg = (getattr(proc, "stdout", "") or "").strip()
                git_pulled.append({"name": name, "path": str(skill_dir), "output": out_msg})
            except Exception as exc:
                failed_repos.append({"source": name, "error": str(exc)})
        else:
            non_git_skills[name] = (status, skill_dir)

    # Resolve provenance: manifest > lockfile > STATUS.md
    by_repo: dict[str, list[tuple[str, str, Path, dict[str, str]]]] = {}
    untracked: list[str] = []

    for name, (status, skill_dir) in sorted(non_git_skills.items()):
        prov: dict[str, str] | None = None
        m_entry = manifest_skills.get(name)
        if isinstance(m_entry, dict) and (m_entry.get("sourceUrl") or m_entry.get("source")):
            norm = normalize_github_repo(str(m_entry.get("sourceUrl") or m_entry.get("source")))
            if norm:
                prov = {"source": norm[0], "sourceUrl": norm[1]}
                if m_entry.get("skillPath"):
                    prov["skillPath"] = str(m_entry["skillPath"])
        if prov is None and name in lock_prov:
            prov = dict(lock_prov[name])
        if prov is None and name in status_prov:
            prov = dict(status_prov[name])

        if prov is None:
            untracked.append(name)
            continue

        by_repo.setdefault(prov["sourceUrl"], []).append((name, status, skill_dir, prov))

    git_env = dict(os.environ)
    git_env["GIT_TERMINAL_PROMPT"] = "0"
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    with tempfile.TemporaryDirectory(prefix="skillgate-update-") as tmp_root:
        tmp_base = Path(tmp_root)
        for repo_idx, (repo_url, items) in enumerate(sorted(by_repo.items())):
            clone_dir = tmp_base / f"repo_{repo_idx}"
            try:
                runner(
                    ["git", "clone", "--depth", "1", "--quiet", repo_url, str(clone_dir)],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    env=git_env,
                    check=True,
                )
            except Exception as exc:
                failed_repos.append({"source": repo_url, "error": str(exc)})
                continue

            commit_sha = ""
            try:
                rev = runner(
                    ["git", "-C", str(clone_dir), "rev-parse", "--short", "HEAD"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=True,
                )
                commit_sha = (getattr(rev, "stdout", "") or "").strip()
            except Exception:
                pass

            for name, status, installed_dir, prov in items:
                src_dir = _find_skill_in_clone(clone_dir, name, prov.get("skillPath"))
                if src_dir is None:
                    not_found_in_repo.append({"name": name, "source": prov["source"]})
                    continue

                if _dir_digest(src_dir) == _dir_digest(installed_dir):
                    unchanged.append(name)
                    if not dry_run:
                        manifest_skills[name] = {
                            "source": prov["source"],
                            "sourceUrl": repo_url,
                            "updatedAt": now_iso,
                            **({"commit": commit_sha} if commit_sha else {}),
                        }
                    continue

                stage_copy = tmp_base / f"stage_{repo_idx}_{name}"
                _copy_skill_tree(src_dir, stage_copy)
                staged_md = stage_copy / "SKILL.md"
                fix_skill_frontmatter(staged_md)
                errs, _ = validate_skill_file(staged_md)
                fatal = [e for e in errs if e.kind in ("yaml_syntax", "missing_field", "duplicate_key")]
                if fatal:
                    validation_failed.append(
                        {"name": name, "source": prov["source"], "errors": [e.to_dict() for e in fatal]}
                    )
                    continue

                if not dry_run:
                    shutil.rmtree(installed_dir)
                    _copy_skill_tree(stage_copy, installed_dir)
                    manifest_skills[name] = {
                        "source": prov["source"],
                        "sourceUrl": repo_url,
                        "updatedAt": now_iso,
                        **({"commit": commit_sha} if commit_sha else {}),
                    }
                updated.append(
                    {
                        "name": name,
                        "status": status,
                        "source": prov["source"],
                        "commit": commit_sha,
                    }
                )

    if not dry_run:
        _save_manifest(manifest_path, manifest)
        if updated or git_pulled:
            SkillGateIndex(cfg).rebuild_skills()
            if update_toggle_index and cfg.skill_dirs:
                parent = cfg.skill_dirs[0].path.parent
                toggle_script = parent / "skills_toggle.py"
                if toggle_script.is_file():
                    runner([sys.executable, str(toggle_script), "index"], cwd=parent, check=True)

    return {
        "dry_run": dry_run,
        "total_installed": len(installed),
        "tracked_count": len(installed) - len(untracked),
        "untracked_count": len(untracked),
        "repos_checked": len(by_repo),
        "git_pulled": git_pulled,
        "updated": updated,
        "unchanged_count": len(unchanged),
        "not_found_in_repo": not_found_in_repo,
        "validation_failed": validation_failed,
        "failed_repos": failed_repos,
        "manifest_path": str(manifest_path),
    }
