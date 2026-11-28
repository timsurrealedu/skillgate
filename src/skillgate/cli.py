"""CLI entrypoint for skillgate."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

from .config import GatewayConfig, SkillDirSpec, default_config_path, load_config, save_config
from .evals import run_eval
from .index import SkillGateIndex
from .installer import install_skills
from .proxy import McpProxyPool
from .scope import resolve_mcp_scope, resolve_mcp_scope_detailed
from .server import create_server
from .validator import fix_skill_frontmatter, lint_skills, validate_skill_file


def _cmd_init(args: argparse.Namespace) -> int:
    cfg = GatewayConfig()
    if args.archwindows:
        aw = Path(args.archwindows).expanduser().resolve()
        cfg.skill_dirs = [
            SkillDirSpec(path=aw / "skills", status="active"),
            SkillDirSpec(path=aw / "skills-optional", status="optional"),
        ]
        cfg.mcp_catalog_path = aw / "mcp-catalog.json"
    else:
        for sd in args.skill_dir or []:
            cfg.skill_dirs.append(SkillDirSpec(path=Path(sd).expanduser().resolve(), status="active"))
        if args.catalog:
            cfg.mcp_catalog_path = Path(args.catalog).expanduser().resolve()
    out_path = save_config(cfg, Path(args.config).expanduser() if args.config else None)
    print(f"Wrote config to {out_path}")
    return 0


def _cmd_index(cfg: GatewayConfig) -> int:
    idx = SkillGateIndex(cfg)
    count = idx.rebuild_skills()
    print(f"Indexed {count} skills into {idx.db_path}")
    return 0


def _cmd_search(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    idx = SkillGateIndex(cfg)
    out = {}
    if args.kind in ("all", "skills"):
        out["skills"] = idx.search_skills(args.query, limit=args.limit)
    if args.kind in ("all", "mcp"):
        out["mcp"] = idx.search_mcp(args.query, cwd=args.cwd, limit=args.limit)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


def _cmd_load(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    idx = SkillGateIndex(cfg)
    data = idx.load_skill(args.name, include_references=args.references)
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0


def _cmd_status(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    idx = SkillGateIndex(cfg)
    idx.ensure_skills_fresh()
    project_root, detected_profiles, in_scope = resolve_mcp_scope_detailed(cfg, cwd=args.cwd)
    payload = {
        "config": str(default_config_path()),
        "platform": cfg.platform,
        "stats": idx.stats(),
        "cwd": args.cwd,
        "detected_project_root": str(project_root) if project_root else None,
        "detected_profiles": detected_profiles,
        "in_scope_mcps": {
            n: {"scope": s.scope, "transport": s.transport, "source": s.source}
            for n, s in sorted(in_scope.items())
        },
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    return 0


async def _probe_async(cfg: GatewayConfig, server: str, cwd: str | None) -> int:
    idx = SkillGateIndex(cfg)
    _, in_scope = resolve_mcp_scope(cfg, cwd=cwd)
    spec = in_scope.get(server)
    if spec is None:
        print(f"Server '{server}' not in scope. Available: {sorted(in_scope)}", file=sys.stderr)
        return 1
    pool = McpProxyPool(idx)
    try:
        tools, from_cache = await pool.list_tools(spec, refresh=True)
        print(
            json.dumps(
                {
                    "server": server,
                    "scope": spec.scope,
                    "from_cache": from_cache,
                    "tool_count": len(tools),
                    "tools": [t["name"] for t in tools],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    finally:
        await pool.close_all()
    return 0


def _cmd_eval(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    idx = SkillGateIndex(cfg)
    dataset = Path(args.dataset) if args.dataset else (Path(__file__).resolve().parents[2] / "tests/eval_dataset.json")
    report = run_eval(idx, dataset)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


def _cmd_lint(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    if args.path:
        target = Path(args.path).expanduser().resolve()
        if target.is_dir():
            target = target / "SKILL.md"
        if not target.is_file():
            print(f"File not found: {target}", file=sys.stderr)
            return 1
        fixed_keys: list[str] = []
        if args.fix:
            modified, fixed_keys = fix_skill_frontmatter(target)
            if modified:
                print(f"Fixed duplicate keys in {target}: {fixed_keys}", file=sys.stderr)
        errs, _ = validate_skill_file(target)
        report = {
            "file": str(target),
            "valid": len(errs) == 0,
            "fixed_keys": fixed_keys,
            "issues": [e.to_dict() for e in errs],
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if len(errs) == 0 else 1

    report = lint_skills(cfg, fix=args.fix)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["invalid"] == 0 else 1


def _cmd_install(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    result = install_skills(
        cfg,
        source=args.source,
        skills=args.skill,
        full_depth=args.full_depth,
        target=args.target,
        force=args.force,
        update_toggle_index=not args.no_toggle_index,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="skillgate", description="Cross-harness unified Skill + MCP lazy gateway")
    parser.add_argument("--config", help="Optional path to skillgate config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Write ~/.config/skillgate/config.json")
    p_init.add_argument("--archwindows", help="Path to ArchWindows directory")
    p_init.add_argument("--skill-dir", action="append", help="Skill directory path (repeatable)")
    p_init.add_argument("--catalog", help="Path to mcp-catalog.json")

    sub.add_parser("serve", help="Run FastMCP stdio gateway server")
    sub.add_parser("index", help="Rebuild SQLite FTS5 skill index")

    p_search = sub.add_parser("search", help="Search skills and in-scope MCPs")
    p_search.add_argument("query")
    p_search.add_argument("--cwd", default=None)
    p_search.add_argument("--kind", choices=("all", "skills", "mcp"), default="all")
    p_search.add_argument("--limit", type=int, default=8)

    p_load = sub.add_parser("load", help="Load full SKILL.md for a skill")
    p_load.add_argument("name")
    p_load.add_argument("--references", action="store_true")

    p_status = sub.add_parser("status", help="Show index stats and resolved MCP scope")
    p_status.add_argument("--cwd", default=None)

    p_probe = sub.add_parser("probe", help="Lazily connect to an MCP server and cache its tools")
    p_probe.add_argument("server")
    p_probe.add_argument("--cwd", default=None)

    p_eval = sub.add_parser("eval", help="Run trigger-recall benchmark")
    p_eval.add_argument("--dataset", default=None)

    p_lint = sub.add_parser("lint", help="Lint and validate skill YAML frontmatter across skill directories")
    p_lint.add_argument("--fix", action="store_true", help="Auto-fix duplicate keys in frontmatter")
    p_lint.add_argument("--path", help="Optional path to a specific skill directory or SKILL.md")

    p_install = sub.add_parser("install", help="Safely stage and install skills into configured skill_dirs")
    p_install.add_argument("source", help="Package, repo, or URL passed to `npx skills add`")
    p_install.add_argument("--skill", nargs="+", default=None, help="Specific skill names to install")
    p_install.add_argument("--full-depth", action="store_true", help="Pass --full-depth to skills CLI")
    p_install.add_argument("--target", choices=("optional", "active"), default="optional")
    p_install.add_argument("--force", action="store_true", help="Overwrite existing skills in place")
    p_install.add_argument("--no-toggle-index", action="store_true", help="Skip running skills_toggle.py index")

    args = parser.parse_args(argv)
    if args.command == "init":
        return _cmd_init(args)

    cfg = load_config(Path(args.config).expanduser() if args.config else None)
    if args.command == "serve":
        create_server(cfg).run()
        return 0
    if args.command == "index":
        return _cmd_index(cfg)
    if args.command == "search":
        return _cmd_search(cfg, args)
    if args.command == "load":
        return _cmd_load(cfg, args)
    if args.command == "status":
        return _cmd_status(cfg, args)
    if args.command == "probe":
        return asyncio.run(_probe_async(cfg, args.server, args.cwd))
    if args.command == "eval":
        return _cmd_eval(cfg, args)
    if args.command == "install":
        return _cmd_install(cfg, args)
    if args.command == "lint":
        return _cmd_lint(cfg, args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
