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
