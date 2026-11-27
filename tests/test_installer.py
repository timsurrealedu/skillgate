"""Tests for the safe `skillgate install` staging and reindexing workflow."""
from pathlib import Path
from types import SimpleNamespace

from skillgate.config import GatewayConfig, SkillDirSpec
from skillgate.index import SkillGateIndex
from skillgate.installer import install_skills


def _make_fake_runner(staged_skills: dict[str, str], seen_cmds: list[list[str]]):
    def fake_runner(cmd, cwd=None, check=True):
        seen_cmds.append(list(cmd))
        if cmd[0] == "npx":
            base = Path(cwd) / ".agents/skills"
            for name, desc in staged_skills.items():
                d = base / name
                d.mkdir(parents=True, exist_ok=True)
                (d / "SKILL.md").write_text(
                    f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n",
                    encoding="utf-8",
                )
        return SimpleNamespace(returncode=0)

    return fake_runner


def test_install_stages_never_global_and_reindexes(tmp_path: Path):
    active_dir = tmp_path / "skills"
    opt_dir = tmp_path / "skills-optional"
    active_dir.mkdir()
    opt_dir.mkdir()

    cfg = GatewayConfig(
        skill_dirs=[
            SkillDirSpec(active_dir, status="active"),
            SkillDirSpec(opt_dir, status="optional"),
        ],
        db_path=tmp_path / "index.db",
    )

    seen_cmds: list[list[str]] = []
    runner = _make_fake_runner(
        {"drizzle-studio": "Inspect SQLite and Postgres tables visually in Drizzle Studio."},
        seen_cmds,
    )

    res = install_skills(
        cfg,
        source="example/skills",
        skills=["drizzle-studio"],
        full_depth=True,
        runner=runner,
    )

    assert seen_cmds and seen_cmds[0][0] == "npx"
    assert "-g" not in seen_cmds[0] and "--global" not in seen_cmds[0]
    assert "--full-depth" in seen_cmds[0]
    assert [x["name"] for x in res["installed"]] == ["drizzle-studio"]
    assert res["total_indexed_skills"] == 1
    assert (opt_dir / "drizzle-studio/SKILL.md").is_file()

    hits = SkillGateIndex(cfg).search_skills("drizzle studio sqlite", limit=3)
    assert hits and hits[0]["name"] == "drizzle-studio"


def test_install_skip_and_force_in_place_across_active_optional(tmp_path: Path):
    active_dir = tmp_path / "skills"
    opt_dir = tmp_path / "skills-optional"
    (active_dir / "existing-skill").mkdir(parents=True)
    (active_dir / "existing-skill/SKILL.md").write_text(
        "---\nname: existing-skill\ndescription: Old active version\n---\n",
        encoding="utf-8",
    )
    opt_dir.mkdir()

    cfg = GatewayConfig(
        skill_dirs=[
            SkillDirSpec(active_dir, status="active"),
            SkillDirSpec(opt_dir, status="optional"),
        ],
        db_path=tmp_path / "index.db",
    )

    seen_cmds: list[list[str]] = []
    runner = _make_fake_runner({"existing-skill": "New updated version"}, seen_cmds)

    # Without --force: skips cleanly
    skipped_res = install_skills(cfg, source="example/skills", runner=runner)
    assert [x["name"] for x in skipped_res["skipped"]] == ["existing-skill"]
    assert skipped_res["installed"] == []
    assert "Old active version" in (active_dir / "existing-skill/SKILL.md").read_text()

    # With --force: updates in place inside active_dir without duplicating into opt_dir
    forced_res = install_skills(cfg, source="example/skills", force=True, runner=runner)
    assert [x["name"] for x in forced_res["updated"]] == ["existing-skill"]
    assert not (opt_dir / "existing-skill").exists()
    assert "New updated version" in (active_dir / "existing-skill/SKILL.md").read_text()
