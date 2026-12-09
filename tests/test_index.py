"""Tests for SQLite FTS5 + BM25 skill index and loader."""
from pathlib import Path

from skillgate.config import GatewayConfig, SkillDirSpec
from skillgate.index import SkillGateIndex


def _write_skill(root: Path, name: str, desc: str, body: str = "# Guide\nUse this workflow.\n") -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}", encoding="utf-8")
    return d


def test_index_and_bm25_search(tmp_path: Path):
    active_dir = tmp_path / "skills"
    opt_dir = tmp_path / "skills-optional"
    supa = _write_skill(
        opt_dir,
        "supabase",
        "Postgres, Row Level Security (RLS), Auth, Edge Functions, and migrations.",
    )
    (supa / "references").mkdir()
    (supa / "references/rls.md").write_text("# RLS\nAlways enable RLS.", encoding="utf-8")

    _write_skill(
        opt_dir,
        "unsloth",
        "Fast 2x LLM fine-tuning with LoRA and QLoRA in 4-bit on Colab GPUs.",
    )
    _write_skill(
        active_dir,
        "earshot",
        "Listen to audio, SFX, music mix, and loudness sync.",
    )

    cfg = GatewayConfig(
        skill_dirs=[
            SkillDirSpec(active_dir, status="active"),
            SkillDirSpec(opt_dir, status="optional"),
        ],
        db_path=tmp_path / "index.db",
    )
    idx = SkillGateIndex(cfg)
    assert idx.rebuild_skills() == 3

    res = idx.search_skills("why is my RLS query returning empty rows in postgres?", limit=3)
    assert res[0]["name"] == "supabase"
    assert res[0]["status"] == "optional"

    llm_res = idx.search_skills("fine tune llama with qlora in colab", limit=3)
    assert llm_res[0]["name"] == "unsloth"

    loaded = idx.load_skill("supabase", include_references=True)
    assert "Row Level Security" in loaded["content"]
    assert "references/rls.md" in loaded["resources"]
    assert "Always enable RLS" in loaded["reference_contents"]["references/rls.md"]
    assert idx.stats()["skills"] == 3


def test_duplicate_skill_prefers_first_dir(tmp_path: Path):
    d1 = tmp_path / "active"
    d2 = tmp_path / "optional"
    _write_skill(d1, "shared-skill", "Active version")
    _write_skill(d2, "shared-skill", "Optional version")

    cfg = GatewayConfig(
        skill_dirs=[SkillDirSpec(d1, "active"), SkillDirSpec(d2, "optional")],
        db_path=tmp_path / "index.db",
    )
    idx = SkillGateIndex(cfg)
    idx.rebuild_skills()
    loaded = idx.load_skill("shared-skill")
    assert loaded["status"] == "active"
    assert "Active version" in loaded["content"]


def test_domain_defaults_and_explicit_yield(tmp_path: Path):
    opt = tmp_path / "skills-optional"
    _write_skill(
        opt,
        "acme-design-system",
        "Primary UI/UX design language and anti-slop engine.",
    )
    _write_skill(
        opt,
        "impeccable",
        "Frontend UI UX design polish critique audit layout typography.",
    )
    _write_skill(
        opt,
        "design-taste-frontend",
        "Anti-slop frontend landing page and website builder.",
    )
    _write_skill(
        opt,
        "shadcn",
        "Shadcn UI dialog button Tailwind components.",
    )
    _write_skill(
        opt,
        "raea",
        "Code-driven video and motion graphics composition.",
    )
    _write_skill(
        opt,
        "remotion-best-practices",
        "Remotion React video composition and captions.",
    )
    _write_skill(
        opt,
        "prisma-client-api",
        "Prisma ORM database schema and nested relations.",
    )

    cfg = GatewayConfig(
        skill_dirs=[SkillDirSpec(opt, status="optional")],
        db_path=tmp_path / "index.db",
        domain_aliases={
            "acme-design-system": "ui ux website webpage landing page startup dashboard deslop anti slop",
        },
        domain_defaults={
            "ui_ux": {
                "skill": "acme-design-system",
                "strong_triggers": ["website", "landing page", "ai slop", "ui ux"],
                "siblings": ["impeccable", "design-taste-frontend", "shadcn"],
                "yield_keywords": ["shadcn", "impeccable", "design-taste-frontend"],
                "note": "Configured UI/UX default.",
            }
        },
    )
    idx = SkillGateIndex(cfg)
    idx.rebuild_skills()

    # Configured UI/UX default promotes acme-design-system to #1
    for prompt in (
        "make a website ui ux design",
        "build a landing page for my startup",
        "redesign this dashboard so it doesnt look like ai slop",
    ):
        res = idx.search_skills(prompt, limit=3)
        assert res[0]["name"] == "acme-design-system", f"{prompt} -> {res}"
        assert res[0]["default_for_domain"] == "ui_ux"

    # Built-in video default promotes raea to #1
    vid_res = idx.search_skills("make a motion graphics promo video with captions", limit=3)
    assert vid_res[0]["name"] == "raea"
    assert vid_res[0]["default_for_domain"] == "video"

    # Explicit sibling / library requests yield cleanly
    assert idx.search_skills("Add a shadcn dialog component", limit=3)[0]["name"] == "shadcn"
    assert idx.search_skills("Use impeccable to polish this page", limit=3)[0]["name"] == "impeccable"
    assert idx.search_skills("Make a remotion video with captions", limit=3)[0]["name"] == "remotion-best-practices"

    # Unrelated domain does not false-trigger acme-design-system
    prisma_res = idx.search_skills("Design a Prisma schema with nested relations", limit=3)
    assert prisma_res[0]["name"] == "prisma-client-api"
    assert "default_for_domain" not in prisma_res[0]

    # Custom domain_defaults override in GatewayConfig
    cfg_custom = GatewayConfig(
        skill_dirs=[SkillDirSpec(opt, status="optional")],
        db_path=tmp_path / "index.db",
        domain_defaults={
            "ui_ux": {
                "skill": "impeccable",
                "strong_triggers": ["website", "ui ux"],
                "siblings": ["acme-design-system", "design-taste-frontend"],
            }
        },
    )
    idx_custom = SkillGateIndex(cfg_custom)
    res_custom = idx_custom.search_skills("make a website ui ux design", limit=3)
    assert res_custom[0]["name"] == "impeccable"
    assert res_custom[0]["default_for_domain"] == "ui_ux"
