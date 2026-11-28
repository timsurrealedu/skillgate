"""Tests for skill frontmatter validation, duplicate key detection, and auto-fixing."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from skillgate.config import GatewayConfig, SkillDirSpec
from skillgate.installer import install_skills
from skillgate.validator import (
    fix_skill_frontmatter,
    lint_skills,
    validate_skill_file,
    validate_skill_text,
)


def test_validate_valid_skill():
    text = """---
name: good-skill
description: A well-formed skill for testing.
metadata:
  version: "1.0.0"
---
# Good Skill
Content here.
"""
    errs, data = validate_skill_text(text, expected_name="good-skill")
    assert errs == []
    assert data is not None
    assert data["name"] == "good-skill"
    assert data["description"] == "A well-formed skill for testing."


def test_validate_duplicate_keys_detected():
    text = """---
name: blender-director
description: Director orchestrating Blender production.
metadata:
  domain: blender
  role: specialist
  role: orchestrator
---
# Body
"""
    errs, data = validate_skill_text(text, expected_name="blender-director")
    dup_errs = [e for e in errs if e.kind == "duplicate_key"]
    assert len(dup_errs) == 1
    assert dup_errs[0].key == "role"
    assert dup_errs[0].line == 6


def test_validate_missing_name_or_description():
    text = """---
license: MIT
---
# Incomplete
"""
    errs, _ = validate_skill_text(text)
    kinds = [e.kind for e in errs]
    assert "missing_field" in kinds
    assert any(e.key == "name" for e in errs)
    assert any(e.key == "description" for e in errs)


def test_validate_name_mismatch():
    text = """---
name: real-name
description: A test skill.
---
"""
    errs, _ = validate_skill_text(text, expected_name="different-folder-name")
    assert any(e.kind == "name_mismatch" for e in errs)


def test_fix_skill_frontmatter_removes_earlier_duplicate(tmp_path: Path):
    skill_dir = tmp_path / "blender-director"
    skill_dir.mkdir()
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(
        """---
name: blender-director
description: Use when starting any Blender asset task.
metadata:
  domain: blender
  role: specialist
  role: orchestrator
---
# Blender Director
""",
        encoding="utf-8",
    )

    # Initially has duplicate error
    errs_before, _ = validate_skill_file(skill_file)
    assert any(e.kind == "duplicate_key" for e in errs_before)

    # Auto-fix
    modified, fixed_keys = fix_skill_frontmatter(skill_file)
    assert modified is True
    assert fixed_keys == ["role"]

    # Now valid!
    errs_after, data_after = validate_skill_file(skill_file)
    assert errs_after == []
    assert data_after["metadata"]["role"] == "orchestrator"
    fixed_text = skill_file.read_text(encoding="utf-8")
    assert "role: specialist" not in fixed_text
    assert "role: orchestrator" in fixed_text


def test_lint_skills_scans_and_fixes(tmp_path: Path):
    skill_dir = tmp_path / "skills"
    bad_dir = skill_dir / "bad-skill"
    bad_dir.mkdir(parents=True)
    (bad_dir / "SKILL.md").write_text(
        """---
name: bad-skill
description: Has duplicate keys
tag: first
tag: second
---
# Bad
""",
        encoding="utf-8",
    )

    cfg = GatewayConfig(skill_dirs=[SkillDirSpec(skill_dir, "active")])

    # Lint without fix reports issue
    report_unfixed = lint_skills(cfg, fix=False)
    assert report_unfixed["total_scanned"] == 1
    assert report_unfixed["invalid"] == 1
    assert any(iss["kind"] == "duplicate_key" for iss in report_unfixed["issues"])

    # Lint with fix cleans it up
    report_fixed = lint_skills(cfg, fix=True)
    assert report_fixed["fixed_count"] == 1
    assert report_fixed["invalid"] == 0


def test_installer_auto_fixes_duplicates_and_rejects_malformed_yaml(tmp_path: Path):
    active_dir = tmp_path / "skills"
    active_dir.mkdir()
    cfg = GatewayConfig(
        skill_dirs=[SkillDirSpec(active_dir, status="active")],
        db_path=tmp_path / "index.db",
    )

    def fake_runner_duplicate(cmd, cwd=None, check=True):
        base = Path(cwd) / ".agents/skills/auto-fixed-skill"
        base.mkdir(parents=True, exist_ok=True)
        (base / "SKILL.md").write_text(
            """---
name: auto-fixed-skill
description: Staged with duplicate key
tag: one
tag: two
---
# Auto Fixed
""",
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0)

    # Must succeed because installer auto-fixes duplicates
    res = install_skills(
        cfg,
        source="example/skills",
        target="active",
        runner=fake_runner_duplicate,
    )
    assert len(res["installed"]) == 1
    installed_skill = active_dir / "auto-fixed-skill/SKILL.md"
    assert installed_skill.is_file()
    errs, _ = validate_skill_file(installed_skill)
    assert errs == []

    # If staged skill has unparseable broken YAML syntax, installer rejects
    def fake_runner_broken_syntax(cmd, cwd=None, check=True):
        base = Path(cwd) / ".agents/skills/broken-skill"
        base.mkdir(parents=True, exist_ok=True)
        (base / "SKILL.md").write_text(
            """---
name: broken-skill
description: [unclosed list
---
""",
            encoding="utf-8",
        )
        return SimpleNamespace(returncode=0)

    with pytest.raises(RuntimeError, match="failed validation"):
        install_skills(
            cfg,
            source="example/skills",
            target="active",
            runner=fake_runner_broken_syntax,
        )
