"""Safe non-global skill installer that stages via `npx skills add` and reindexes."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Sequence

from .config import GatewayConfig
from .index import SkillGateIndex
from .updater import record_installed_sources
from .validator import fix_skill_frontmatter, validate_skill_file


def resolve_target_dir(cfg: GatewayConfig, target: str) -> Path:
    """Resolve the destination directory for `target` ('optional' or 'active')."""
    if not cfg.skill_dirs:
        raise ValueError("No skill_dirs configured; run `skillgate init` first.")
    for spec in cfg.skill_dirs:
        if spec.status == target:
            return spec.path
    if target == "optional":
        return cfg.skill_dirs[0].path
    raise ValueError(f"No configured skill_dir with status={target!r}.")


def _find_existing(cfg: GatewayConfig, name: str) -> tuple[str, Path] | None:
    for spec in cfg.skill_dirs:
        candidate = spec.path / name
        if (candidate / "SKILL.md").is_file():
            return spec.status, candidate
    return None


def install_skills(
    cfg: GatewayConfig,
    source: str,
    skills: Sequence[str] | None = None,
    full_depth: bool = False,
    target: str = "optional",
    force: bool = False,
    update_toggle_index: bool = True,
    runner: Callable[..., Any] = subprocess.run,
) -> dict[str, Any]:
    """Stage skills from `source` into a temp directory, copy to target dir, and reindex."""
    dest_dir = resolve_target_dir(cfg, target)
    dest_dir.mkdir(parents=True, exist_ok=True)

    cmd = ["npx", "-y", "skills", "add", source, "--agent", "codex", "--copy", "-y"]
    if full_depth:
        cmd.append("--full-depth")
    if skills:
        cmd.append("--skill")
        cmd.extend(skills)

    installed: list[dict[str, str]] = []
    updated: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []

    with tempfile.TemporaryDirectory(prefix="skillgate-install-") as tmp:
        stage_root = Path(tmp)
        runner(cmd, cwd=stage_root, check=True)

        staged_root = stage_root / ".agents/skills"
        staged_dirs = (
            [
                p
                for p in sorted(staged_root.iterdir())
                if p.is_dir() and (p / "SKILL.md").is_file()
            ]
            if staged_root.is_dir()
            else []
        )
        if not staged_dirs:
            raise RuntimeError(f"No skills staged from {source!r} into {staged_root}")

        for src in staged_dirs:
            name = src.name
            skill_md = src / "SKILL.md"
            if skill_md.is_file():
                fix_skill_frontmatter(skill_md)
                val_errs, _ = validate_skill_file(skill_md)
                fatal = [e for e in val_errs if e.kind in ("yaml_syntax", "missing_field", "duplicate_key")]
                if fatal:
                    raise RuntimeError(
                        f"Staged skill {name!r} failed validation: "
                        + "; ".join(e.message for e in fatal)
                    )

            existing = _find_existing(cfg, name)
            if existing is not None:
                ex_status, ex_path = existing
                if not force:
                    skipped.append({"name": name, "status": ex_status, "path": str(ex_path)})
                    continue
                shutil.rmtree(ex_path)
                shutil.copytree(src, ex_path, symlinks=False)
                updated.append({"name": name, "status": ex_status, "path": str(ex_path)})
            else:
                out_path = dest_dir / name
                shutil.copytree(src, out_path, symlinks=False)
                installed.append({"name": name, "status": target, "path": str(out_path)})

    if installed or updated:
        record_installed_sources(cfg, source, [x["name"] for x in (*installed, *updated)])
    total_indexed = SkillGateIndex(cfg).rebuild_skills()

    parent = dest_dir.parent
    ran_toggle_index = False
    ran_arch_sync = False
    if installed or updated:
        toggle_script = parent / "skills_toggle.py"
        if update_toggle_index and toggle_script.is_file():
            runner([sys.executable, str(toggle_script), "index"], cwd=parent, check=True)
            ran_toggle_index = True
        sync_script = parent / "sync_arch_skills.py"
        if target == "active" and os.name != "nt" and sync_script.is_file():
            runner([sys.executable, str(sync_script)], cwd=parent, check=True)
            ran_arch_sync = True

    return {
        "source": source,
        "target_dir": str(dest_dir),
        "installed": installed,
        "updated": updated,
        "skipped": skipped,
        "total_indexed_skills": total_indexed,
        "ran_toggle_index": ran_toggle_index,
        "ran_arch_sync": ran_arch_sync,
    }
