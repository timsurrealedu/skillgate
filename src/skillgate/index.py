"""SQLite FTS5 + BM25 index over skills and lazily cached MCP tools."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from typing import Any

from .config import GatewayConfig
from .scope import resolve_mcp_scope

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "do",
    "for", "from", "get", "how", "i", "if", "in", "into", "is", "it", "its",
    "me", "my", "no", "not", "of", "on", "or", "our", "out", "so", "that",
    "the", "their", "them", "then", "there", "these", "this", "to", "up",
    "use", "using", "want", "was", "we", "what", "when", "where", "which",
    "who", "why", "will", "with", "work", "you", "your",
}

FTS_RESERVED = {"and", "or", "not", "near"}

DOMAIN_ALIASES: dict[str, str] = {
    "supabase": "postgres postgresql rls row level security auth storage edge functions",
    "supabase-postgres-best-practices": "sql postgres index migration schema query explain slow",
    "prisma-client-api": "prisma orm database crud findmany transaction schema",
    "prisma-database-setup": "prisma postgres sqlite database setup migrate",
    "drizzle-orm-patterns": "drizzle orm typescript sql sqlite postgres migration",
    "fastapi": "python api pydantic sse streaming endpoint backend",
    "nodejs-backend-patterns": "express fastify node rest graphql middleware api backend",
    "typescript-advanced-types": "typescript generics conditional mapped types type safety",
    "tauri-v2": "tauri desktop rust ipc capabilities invoke emit",
    "rust-best-practices": "rust cargo borrow ownership result async idiom",
    "impeccable": "frontend ui ux design polish critique audit layout typography spacing colorize",
    "timmy-touch": "ui ux design language frontend web app mobile desktop deslop anti slop gruvbox pastel dark retro futurism website component redesign polish",
    "ui-taste": "ui anti slop visual design redesign polish screenshot verification",
    "ui-ux-pro-max": "ui ux design system palette font pairing accessibility chart",
    "shadcn": "shadcn ui radix tailwind components dialog button form",
    "migrate-radix-to-base": "radix base ui migration components react",
    "frontend-design": "landing page visual design website hero typography",
    "vercel-react-best-practices": "react nextjs performance bundle rendering ssr",
    "playwright-best-practices": "playwright e2e browser test flaky pom screenshot",
    "seo-audit": "seo meta ranking search traffic crawl audit",
    "accessibility": "a11y wcag aria keyboard contrast screen reader",
    "core-web-vitals": "lcp inp cls web vitals performance speed",
    "semgrep": "static analysis sast security scan vulnerability taint",
    "security-best-practices": "owasp appsec security audit hardening auth injection",
    "security-threat-model": "threat model stride abuse path trust boundary",
    "security-and-hardening": "harden input validation csrf xss cookie session auth",
    "differential-review": "pr diff security review blast radius regression",
    "unsloth": "colab fine tuning lora qlora llama qwen gemma vram 4bit",
    "colab-operator": "google colab gpu tpu notebook runtime sync",
    "peft-fine-tuning": "lora qlora adapter peft transformers fine tuning",
    "trl-training": "sft dpo grpo kto rlhf trl trainer huggingface",
    "hf-mem": "vram gpu memory estimate huggingface model size fit",
    "huggingface-datasets": "dataset viewer splits parquet rows huggingface",
    "evaluating-llms-harness": "benchmark eval mmlu humaneval gsm8k llm quality",
    "gguf-quantization": "gguf llama cpp quantize ollama cpu local inference",
    "finetuning-method-selection": "rag prompting sft dpo grpo choose finetuning",
    "earshot": "audio listen sound sfx music loudness lufs sync video trim",
    "raea": "video motion graphics render captions 2d 3d composition",
    "raea-bevy": "bevy 3d scene mesh camera light gltf",
    "real-sfx": "sound effects whoosh hit click foley motion video",
    "real-sound": "soundtrack music score mix master video audio",
    "reverse-engineer-anything": "reverse engineer binary apk electron wasm firmware decompile",
    "reverse-engineering": "ghidra ida il2cpp mono decompile game mod hook",
    "grill-with-docs": "interview plan design spec adr glossary architecture",
    "ask-matt": "which skill workflow matt pocock route",
    "domain-modeling": "glossary ubiquitous language domain terms adr",
    "improve-codebase-architecture": "deep modules refactor architecture shallow seams",
    "diagnosing-bugs": "debug hard bug flaky regression trace",
    "tdd": "test driven development red green refactor unit test",
    "code-review": "review pr branch diff standards spec",
    "retro": "retrospective session lessons steering rules",
    "android-dev": "android kotlin compose gradle mobile app",
    "mcp-builder": "mcp model context protocol server fastmcp tool schema",
    "icm-architect": "icm interpretable context methodology folder structure workspace pipeline numbered folders context md agents md stages",
}


@dataclass(frozen=True)
class SkillRecord:
    name: str
    path: str
    source_dir: str
    status: str
    description: str
    tags: str
    headings: str
    body_preview: str
    mtime: float
    usage_count: int = 0


def parse_skill_markdown(path: Path) -> tuple[str, str, str, str]:
    """Extract (description, tags, headings, body_preview) from SKILL.md."""
    text = path.read_text(encoding="utf-8", errors="ignore")
    fm_match = re.match(r"^\s*---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
    fm = fm_match.group(1) if fm_match else ""
    body = fm_match.group(2) if fm_match else text

    desc = ""
    d_match = re.search(r"^description:[ \t]*(.*)$", fm, re.M)
    if d_match:
        val = d_match.group(1).strip()
        if val in ("", ">", "|", ">-", "|-"):
            block = re.search(r"^description:.*\n((?:[ \t]+.*\n?)+)", fm, re.M)
            if block:
                val = " ".join(line.strip() for line in block.group(1).splitlines())
        desc = val.strip("\"'")

    tags = ""
    t_match = re.search(r"^tags:[ \t]*(.*)$", fm, re.M)
    if t_match:
        tags = t_match.group(1).strip().strip("[]\"'")

    headings = " ".join(
        m.group(1).strip() for m in re.finditer(r"^#{1,3}[ \t]+(.+)$", body, re.M)
    )
    body_clean = re.sub(r"```.*?```", " ", body, flags=re.S)
    body_clean = re.sub(r"\s+", " ", body_clean).strip()
    preview = (headings + " " + body_clean)[:900]
    return desc, tags, headings[:300], preview


def tokenize_query(query: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]+", query.lower())
    out: list[str] = []
    for tok in tokens:
        if len(tok) < 2 or tok in STOPWORDS or tok in FTS_RESERVED:
            continue
        if tok not in out:
            out.append(tok)
    return out


class SkillGateIndex:
    """Persistent SQLite FTS5 index for skills and cached MCP tool schemas."""

    def __init__(self, config: GatewayConfig):
        self.config = config
        self.db_path = config.db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path)
        con.row_factory = sqlite3.Row
        return con

    def _init_db(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS skills (
                    name TEXT PRIMARY KEY,
                    path TEXT NOT NULL,
                    source_dir TEXT NOT NULL,
                    status TEXT NOT NULL,
                    description TEXT NOT NULL,
                    tags TEXT NOT NULL,
                    headings TEXT NOT NULL,
                    body_preview TEXT NOT NULL,
                    mtime REAL NOT NULL,
                    usage_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5(
                    name, tags, description, aliases, body_preview,
                    tokenize='porter unicode61'
                );
                CREATE TABLE IF NOT EXISTS mcp_servers (
                    name TEXT PRIMARY KEY,
                    scope TEXT NOT NULL,
                    transport TEXT NOT NULL,
                    source TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mcp_tools (
                    server TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    input_schema_json TEXT NOT NULL,
                    PRIMARY KEY (server, tool_name)
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS mcp_tools_fts USING fts5(
                    server, tool_name, description,
                    tokenize='porter unicode61'
                );
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def _discover_skills(self) -> list[SkillRecord]:
        by_name: dict[str, SkillRecord] = {}
        for spec in self.config.skill_dirs:
            base = spec.path
            if not base.is_dir():
                continue
            for entry in sorted(base.iterdir()):
                if entry.name.startswith(".") or not entry.is_dir():
                    continue
                skill_md = entry / "SKILL.md"
                if not skill_md.is_file():
                    continue
                # Preserve first-seen (e.g. active before optional) if duplicate name exists.
                if entry.name in by_name:
                    continue
                desc, tags, headings, preview = parse_skill_markdown(skill_md)
                by_name[entry.name] = SkillRecord(
                    name=entry.name,
                    path=str(skill_md),
                    source_dir=str(base),
                    status=spec.status,
                    description=desc,
                    tags=tags,
                    headings=headings,
                    body_preview=preview,
                    mtime=skill_md.stat().st_mtime,
                )
        return list(by_name.values())

    def rebuild_skills(self) -> int:
        """Scan configured skill_dirs and rebuild the skills FTS index, preserving usage_count."""
        records = self._discover_skills()
        with self._connect() as con:
            usage_map = {
                row["name"]: int(row["usage_count"])
                for row in con.execute("SELECT name, usage_count FROM skills")
            }
            con.execute("DELETE FROM skills")
            con.execute("DELETE FROM skills_fts")
            for rec in records:
                usage = usage_map.get(rec.name, 0)
                aliases = DOMAIN_ALIASES.get(rec.name, "") + " " + rec.name.replace("-", " ")
                cur = con.execute(
                    """
                    INSERT INTO skills(
                        name, path, source_dir, status, description, tags,
                        headings, body_preview, mtime, usage_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rec.name,
                        rec.path,
                        rec.source_dir,
                        rec.status,
                        rec.description,
                        rec.tags,
                        rec.headings,
                        rec.body_preview,
                        rec.mtime,
                        usage,
                    ),
                )
                con.execute(
                    """
                    INSERT INTO skills_fts(rowid, name, tags, description, aliases, body_preview)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (cur.lastrowid, rec.name, rec.tags, rec.description, aliases, rec.body_preview),
                )
            con.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('skills_indexed_at', ?)",
                (str(time.time()),),
            )
        return len(records)

    def ensure_skills_fresh(self) -> int:
        with self._connect() as con:
            existing = {
                row["name"]: float(row["mtime"])
                for row in con.execute("SELECT name, mtime FROM skills")
            }
        # Quick disk stat check against configured directories.
        disk: dict[str, float] = {}
        for spec in self.config.skill_dirs:
            if not spec.path.is_dir():
                continue
            for entry in spec.path.iterdir():
                if entry.name.startswith(".") or not entry.is_dir():
                    continue
                skill_md = entry / "SKILL.md"
                if skill_md.is_file() and entry.name not in disk:
                    disk[entry.name] = skill_md.stat().st_mtime
        if not existing or disk != existing:
            return self.rebuild_skills()
        return len(existing)

    def cache_mcp_tools(
        self,
        server: str,
        tools: list[dict[str, Any]],
        scope: str = "global",
        transport: str = "stdio",
        source: str = "",
    ) -> int:
        """Persist discovered MCP tool definitions in SQLite + FTS5."""
        with self._connect() as con:
            con.execute(
                """
                INSERT OR REPLACE INTO mcp_servers(name, scope, transport, source, updated_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (server, scope, transport, source, time.time()),
            )
            con.execute("DELETE FROM mcp_tools WHERE server = ?", (server,))
            con.execute("DELETE FROM mcp_tools_fts WHERE server = ?", (server,))
            for tool in tools:
                tname = str(tool.get("name", ""))
                desc = str(tool.get("description") or "")
                schema_json = json.dumps(tool.get("inputSchema") or {}, ensure_ascii=False)
                cur = con.execute(
                    """
                    INSERT INTO mcp_tools(server, tool_name, description, input_schema_json)
                    VALUES (?, ?, ?, ?)
                    """,
                    (server, tname, desc, schema_json),
                )
                con.execute(
                    """
                    INSERT INTO mcp_tools_fts(rowid, server, tool_name, description)
                    VALUES (?, ?, ?, ?)
                    """,
                    (cur.lastrowid, server, tname.replace("_", " ").replace("-", " ") + " " + tname, desc),
                )
        return len(tools)

    def get_cached_mcp_tools(self, server: str) -> list[dict[str, Any]] | None:
        with self._connect() as con:
            srv = con.execute("SELECT 1 FROM mcp_servers WHERE name = ?", (server,)).fetchone()
            if not srv:
                return None
            rows = con.execute(
                "SELECT tool_name, description, input_schema_json FROM mcp_tools WHERE server = ? ORDER BY tool_name",
                (server,),
            ).fetchall()
        return [
            {
                "name": row["tool_name"],
                "description": row["description"],
                "inputSchema": json.loads(row["input_schema_json"]),
            }
            for row in rows
        ]

    def search_skills(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        self.ensure_skills_fresh()
        tokens = tokenize_query(query)
        if not tokens:
            with self._connect() as con:
                rows = con.execute(
                    "SELECT name, status, description, path, usage_count FROM skills ORDER BY usage_count DESC, name LIMIT ?",
                    (limit,),
                ).fetchall()
            return [
                {
                    "kind": "skill",
                    "name": r["name"],
                    "status": r["status"],
                    "description": r["description"],
                    "path": r["path"],
                    "score": float(r["usage_count"]),
                }
                for r in rows
            ]

        match_expr = " OR ".join(tokens)
        q_lower = query.lower()
        with self._connect() as con:
            rows = con.execute(
                """
                SELECT s.name, s.status, s.description, s.path, s.usage_count,
                       bm25(skills_fts, 10.0, 5.0, 4.0, 6.0, 1.0) AS raw_bm25
                FROM skills_fts
                JOIN skills s ON s.rowid = skills_fts.rowid
                WHERE skills_fts MATCH ?
                ORDER BY raw_bm25 ASC
                LIMIT ?
                """,
                (match_expr, max(limit * 4, 30)),
            ).fetchall()

        scored: list[dict[str, Any]] = []
        for r in rows:
            name_l = r["name"].lower()
            desc_l = r["description"].lower()
            name_tokens = set(re.findall(r"[a-z0-9]+", name_l))
            alias_tokens = set(re.findall(r"[a-z0-9]+", DOMAIN_ALIASES.get(r["name"], "").lower()))
            desc_tokens = set(re.findall(r"[a-z0-9]+", desc_l))
            overlap = sum(1 for t in tokens if t in name_tokens or t in desc_tokens or t in alias_tokens)
            exact_name_bonus = 6.0 if name_l in q_lower else (3.0 if any(t in name_tokens for t in tokens) else 0.0)
            usage_bonus = 0.2 * math.log1p(max(0, int(r["usage_count"])))
            score = -float(r["raw_bm25"]) + 1.5 * overlap + exact_name_bonus + usage_bonus
            scored.append(
                {
                    "kind": "skill",
                    "name": r["name"],
                    "status": r["status"],
                    "description": r["description"],
                    "path": r["path"],
                    "score": round(score, 4),
                }
            )

        if not scored:
            # Substring fallback if FTS5 rejected tokens.
            with self._connect() as con:
                for r in con.execute("SELECT name, status, description, path FROM skills"):
                    hay = (r["name"] + " " + r["description"]).lower()
                    hits = sum(1 for t in tokens if t in hay)
                    if hits:
                        scored.append(
                            {
                                "kind": "skill",
                                "name": r["name"],
                                "status": r["status"],
                                "description": r["description"],
                                "path": r["path"],
                                "score": float(hits),
                            }
                        )

        scored.sort(key=lambda x: (-x["score"], x["name"]))
        return scored[:limit]

    def search_mcp(
        self, query: str, cwd: str | Path | None = None, limit: int = 8
    ) -> list[dict[str, Any]]:
        _, in_scope = resolve_mcp_scope(self.config, cwd=cwd)
        if not in_scope:
            return []
        tokens = tokenize_query(query)
        results: list[dict[str, Any]] = []

        # 1. Search cached tools strictly for in-scope servers.
        if tokens:
            match_expr = " OR ".join(tokens)
            with self._connect() as con:
                rows = con.execute(
                    """
                    SELECT m.server, m.tool_name, m.description,
                           bm25(mcp_tools_fts, 3.0, 8.0, 4.0) AS raw_bm25
                    FROM mcp_tools_fts
                    JOIN mcp_tools m ON m.rowid = mcp_tools_fts.rowid
                    WHERE mcp_tools_fts MATCH ?
                    ORDER BY raw_bm25 ASC
                    LIMIT 40
                    """,
                    (match_expr,),
                ).fetchall()
            for r in rows:
                srv = r["server"]
                if srv not in in_scope:
                    continue
                spec = in_scope[srv]
                results.append(
                    {
                        "kind": "mcp_tool",
                        "server": srv,
                        "tool": r["tool_name"],
                        "scope": spec.scope,
                        "description": r["description"],
                        "score": round(-float(r["raw_bm25"]) + (1.0 if spec.scope == "project" else 0.0), 4),
                    }
                )

        # 2. Match in-scope MCP server names / aliases directly (even before probing).
        matched_servers = {item["server"] for item in results}
        for srv_name, spec in in_scope.items():
            hay = (srv_name + " " + DOMAIN_ALIASES.get(srv_name, "")).lower()
            hits = sum(1 for t in tokens if t in hay) if tokens else 1
            if hits or (not tokens and spec.scope == "project"):
                if srv_name not in matched_servers or hits:
                    results.append(
                        {
                            "kind": "mcp_server",
                            "server": srv_name,
                            "scope": spec.scope,
                            "transport": spec.transport,
                            "source": spec.source,
                            "description": f"{spec.scope}-scoped MCP server ({spec.transport})",
                            "score": round(float(hits * 2.0) + (1.5 if spec.scope == "project" else 0.0), 4),
                        }
                    )

        results.sort(key=lambda x: (-x["score"], x["server"], x.get("tool", "")))
        return results[:limit]

    def load_skill(self, name: str, include_references: bool = False) -> dict[str, Any]:
        self.ensure_skills_fresh()
        with self._connect() as con:
            row = con.execute("SELECT * FROM skills WHERE name = ?", (name,)).fetchone()
            if not row:
                raise KeyError(f"Skill not found: {name}")
            con.execute("UPDATE skills SET usage_count = usage_count + 1 WHERE name = ?", (name,))

        skill_md = Path(row["path"])
        content = skill_md.read_text(encoding="utf-8", errors="ignore")
        base_dir = skill_md.parent
        resources: list[str] = []
        for sub in ("references", "reference", "scripts", "templates", "assets"):
            sub_dir = base_dir / sub
            if sub_dir.is_dir():
                for child in sorted(sub_dir.rglob("*")):
                    if child.is_file():
                        resources.append(child.relative_to(base_dir).as_posix())

        result: dict[str, Any] = {
            "name": row["name"],
            "status": row["status"],
            "path": str(skill_md),
            "base_dir": str(base_dir),
            "resources": resources[:50],
            "content": content,
        }
        if include_references and resources:
            refs: dict[str, str] = {}
            for rel in resources[:8]:
                p = base_dir / rel
                if p.suffix.lower() in (".md", ".txt", ".json", ".yaml", ".yml"):
                    refs[rel] = p.read_text(encoding="utf-8", errors="ignore")[:8000]
            result["reference_contents"] = refs
        return result

    def stats(self) -> dict[str, int]:
        with self._connect() as con:
            skills_n = con.execute("SELECT COUNT(*) FROM skills").fetchone()[0]
            servers_n = con.execute("SELECT COUNT(*) FROM mcp_servers").fetchone()[0]
            tools_n = con.execute("SELECT COUNT(*) FROM mcp_tools").fetchone()[0]
        return {"skills": int(skills_n), "cached_servers": int(servers_n), "cached_tools": int(tools_n)}
