"""Tests for skill provenance tracking and `skillgate update`."""
import json
from pathlib import Path
import subprocess

from skillgate.config import GatewayConfig, SkillDirSpec
from skillgate.updater import (
    parse_status_md_provenance,
    record_installed_sources,
    update_all_skills,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_upstream_repo(repo_dir: Path, skill_name: str, desc_v1: str) -> None:
    repo_dir.mkdir(parents=True)
    _git(repo_dir, "init")
    _git(repo_dir, "config", "user.email", "test@example.com")
    _git(repo_dir, "config", "user.name", "Test")
    sdir = repo_dir / "skills" / skill_name
    sdir.mkdir(parents=True)
    (sdir / "SKILL.md").write_text(
        f"---\nname: {skill_name}\ndescription: {desc_v1}\n---\n# {skill_name}\nv1\n",
        encoding="utf-8",
    )
    _git(repo_dir, "add", "-A")
    _git(repo_dir, "commit", "-m", "v1")


def test_update_all_skills_from_manifest_and_git_pull(tmp_path: Path):
    upstream = tmp_path / "upstream_repo"
    _init_upstream_repo(upstream, "demo-skill", "Version 1 description")

    # Install v1 copy (no .git) into skills-optional/demo-skill
    opt_dir = tmp_path / "skills-optional"
    inst_dir = opt_dir / "demo-skill"
    inst_dir.mkdir(parents=True)
    (inst_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Version 1 description\n---\n# demo-skill\nv1\n",
        encoding="utf-8",
    )

    # Also test direct .git skill in skills/
    active_dir = tmp_path / "skills"
    direct_upstream = tmp_path / "direct_upstream"
    _init_upstream_repo(direct_upstream, "direct-skill", "Direct v1")
    subprocess.run(
        ["git", "clone", str(direct_upstream), str(active_dir / "direct-skill")],
        check=True,
        capture_output=True,
    )
    (active_dir / "direct-skill/SKILL.md").write_text(
        "---\nname: direct-skill\ndescription: Direct v1\n---\n", encoding="utf-8"
    )
    _git(active_dir / "direct-skill", "config", "user.email", "test@example.com")
    _git(active_dir / "direct-skill", "config", "user.name", "Test")

    cfg = GatewayConfig(
        skill_dirs=[
            SkillDirSpec(active_dir, status="active"),
            SkillDirSpec(opt_dir, status="optional"),
        ],
        db_path=tmp_path / "index.db",
    )
    record_installed_sources(cfg, f"file://{upstream}", ["demo-skill"])

    # Push v2 to upstream
    (upstream / "skills/demo-skill/SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: Version 2 description\n---\n# demo-skill\nv2\n",
        encoding="utf-8",
    )
    _git(upstream, "add", "-A")
    _git(upstream, "commit", "-m", "v2")

    # Dry run detects update without modifying disk
    dry = update_all_skills(
        cfg,
        lock_path=tmp_path / "missing-lock.json",
        status_md=tmp_path / "missing-STATUS.md",
        dry_run=True,
    )
    assert [u["name"] for u in dry["updated"]] == ["demo-skill"]
    assert "Version 1" in (inst_dir / "SKILL.md").read_text(encoding="utf-8")

    # Real run updates demo-skill to v2 and pulls direct-skill
    res = update_all_skills(
        cfg,
        lock_path=tmp_path / "missing-lock.json",
        status_md=tmp_path / "missing-STATUS.md",
        dry_run=False,
    )
    assert [u["name"] for u in res["updated"]] == ["demo-skill"]
    assert any(g["name"] == "direct-skill" for g in res["git_pulled"])
    assert "Version 2" in (inst_dir / "SKILL.md").read_text(encoding="utf-8")

    # Second pass reports unchanged
    res2 = update_all_skills(
        cfg,
        lock_path=tmp_path / "missing-lock.json",
        status_md=tmp_path / "missing-STATUS.md",
        dry_run=False,
    )
    assert res2["updated"] == []
    assert res2["unchanged_count"] == 1


def test_parse_status_md_provenance_skips_collision_notes(tmp_path: Path):
    status = tmp_path / "STATUS.md"
    status.write_text(
        """
- `obra/superpowers` (10): `executing-plans`, `writing-plans` (skipped `brainstorming` collision)
- `getsentry/skills` (8): `code-simplifier` (skipped `code-review` collision)
- *Design:* `anthropics/skills` (`frontend-design`), `shadcn-ui/ui` (`shadcn`)
""",
        encoding="utf-8",
    )
    prov = parse_status_md_provenance(status)
    assert prov["executing-plans"]["source"] == "obra/superpowers"
    assert prov["code-simplifier"]["source"] == "getsentry/skills"
    assert prov["frontend-design"]["source"] == "anthropics/skills"
    assert prov["shadcn"]["source"] == "shadcn-ui/ui"
    assert "brainstorming" not in prov
    assert "code-review" not in prov
