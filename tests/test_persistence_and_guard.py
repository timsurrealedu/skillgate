"""Tests for 2-scope skill persistence, large-SKILL.md size guard, and graphify default."""
import json
from pathlib import Path

import pytest

from skillgate.config import GatewayConfig, SkillDirSpec
from skillgate.index import SkillGateIndex
from skillgate.persistence import (
    MAX_GLOBAL_PERSISTENT,
    get_active_persistent_skills,
    normalize_project_key,
    persist_skill,
    unpersist_skill,
)
from skillgate.server import create_server


def _write_skill(root: Path, name: str, desc: str, body: str) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}", encoding="utf-8")
    return d


async def _call_tool(srv, name: str, args: dict) -> dict:
    res = await srv.call_tool(name, args)
    blocks = getattr(res, "content", res)
    return json.loads(blocks[0].text)


def test_normalize_project_key_cross_os():
    arch = "/home/alice/Workspace/Projects/Apps/ExampleApp/src"
    win = r"C:\Users\alice\Workspace\Projects\Apps\ExampleApp\src"
    assert normalize_project_key(arch) == "Projects/Apps/ExampleApp/src"
    assert normalize_project_key(win) == "Projects/Apps/ExampleApp/src"


def test_two_scope_persistence_and_global_cap(tmp_path: Path):
    opt = tmp_path / "skills-optional"
    for n in ("attention-kind", "ponytail", "graphify", "extra-skill", "supabase"):
        _write_skill(opt, n, f"{n} skill", f"# {n}\n")

    cfg = GatewayConfig(
        skill_dirs=[SkillDirSpec(opt, status="optional")],
        db_path=tmp_path / "index.db",
    )

    proj_a = tmp_path / "Workspace/Projects/Apps/Alpha"
    proj_b = tmp_path / "Workspace/Projects/Games/Beta"
    proj_a.mkdir(parents=True)
    proj_b.mkdir(parents=True)

    # Project-scoped persistence is isolated per project and matches subdirectories
    persist_skill(cfg, "supabase", scope="project", cwd=proj_a, reason="Backend DB")
    sub_a = proj_a / "packages/api"
    sub_a.mkdir(parents=True)
    active_a = get_active_persistent_skills(cfg, sub_a)
    active_b = get_active_persistent_skills(cfg, proj_b)
    assert [s["name"] for s in active_a["project"]] == ["supabase"]
    assert active_b["project"] == []

    # Global persistence enforces MAX_GLOBAL_PERSISTENT = 3 cap
    persist_skill(cfg, "attention-kind", scope="global", reason="ADHD readability")
    persist_skill(cfg, "ponytail", scope="global", reason="Minimal code")
    persist_skill(cfg, "graphify", scope="global", reason="Codebase graph")
    with pytest.raises(ValueError, match="cap"):
        persist_skill(cfg, "extra-skill", scope="global", reason="Over cap")

    assert len(get_active_persistent_skills(cfg, proj_b)["global"]) == MAX_GLOBAL_PERSISTENT

    # Unpersist removes cleanly
    unp = unpersist_skill(cfg, "supabase", scope="project", cwd=sub_a)
    assert unp["removed"] is True
    assert get_active_persistent_skills(cfg, proj_a)["project"] == []


def test_load_skill_size_guard_outline_and_graphify_default(tmp_path: Path):
    opt = tmp_path / "skills-optional"
    _write_skill(opt, "small-skill", "Small skill", "# Small\nHello world.\n")
    big_body = "# Big Skill\n\n## Section One\n" + ("x" * 15_000) + "\n\n## Section Two\n" + ("y" * 15_000)
    _write_skill(opt, "huge-skill", "Huge skill", big_body)
    _write_skill(opt, "graphify", "Codebase knowledge graph with god nodes and blast radius.", "# Graphify\n")
    _write_skill(opt, "codebase-design", "Design deep modules.", "# Codebase Design\n")

    cfg = GatewayConfig(
        skill_dirs=[SkillDirSpec(opt, status="optional")],
        db_path=tmp_path / "index.db",
    )
    idx = SkillGateIndex(cfg)
    idx.rebuild_skills()

    # Small skill loads verbatim
    small = idx.load_skill("small-skill")
    assert small["truncated"] is False
    assert "Hello world." in small["content"]

    # Large skill truncates cleanly with line-numbered headings
    huge = idx.load_skill("huge-skill", max_chars=4000)
    assert huge["truncated"] is True
    assert huge["total_chars"] > 30_000
    assert len(huge["content"]) == 4000
    assert any("Section Two" in h for h in huge["headings"])

    # Outline mode omits content
    out = idx.load_skill("huge-skill", outline=True)
    assert out["outline"] is True
    assert "content" not in out
    assert any("Section One" in h for h in out["headings"])

    # Full load when max_chars=0
    full = idx.load_skill("huge-skill", max_chars=0)
    assert full["truncated"] is False
    assert len(full["content"]) == full["total_chars"]

    # Graphify default ranks #1 for knowledge graph / blast radius
    res = idx.search_skills("build a knowledge graph and check blast radius", limit=3)
    assert res[0]["name"] == "graphify"
    assert res[0]["default_for_domain"] == "codebase_graph"


@pytest.mark.asyncio
async def test_server_persistence_lifecycle(tmp_path: Path):
    opt = tmp_path / "skills-optional"
    _write_skill(opt, "acme-design-system", "UI/UX default.", "# Acme Design\n")
    proj = tmp_path / "Workspace/Projects/Apps/Demo"
    proj.mkdir(parents=True)

    cfg = GatewayConfig(
        skill_dirs=[SkillDirSpec(opt, status="optional")],
        db_path=tmp_path / "index.db",
    )
    SkillGateIndex(cfg).rebuild_skills()
    srv = create_server(cfg)

    try:
        loaded = await _call_tool(
            srv,
            "load_skill",
            {"name": "acme-design-system", "persist": "project", "cwd": str(proj), "reason": "Frontend"},
        )
        assert loaded["persisted"] == "project"
        assert loaded["pinned"] is True

        search = await _call_tool(
            srv, "search_capabilities", {"query": "ui", "cwd": str(proj)}
        )
        assert [s["name"] for s in search["persistent_skills"]["project"]] == ["acme-design-system"]

        status = await _call_tool(srv, "gateway_status", {"cwd": str(proj)})
        assert [s["name"] for s in status["persistent_skills"]["project"]] == ["acme-design-system"]

        unp = await _call_tool(
            srv,
            "session_skills",
            {"action": "unpersist", "name": "acme-design-system", "scope": "project", "cwd": str(proj)},
        )
        assert unp["removed"] is True
        assert unp["persistent_skills"]["project"] == []
    finally:
        await srv._skillgate_pool.close_all()
