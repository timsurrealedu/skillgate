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
from .server import _compact_desc, _match_tool, create_server
from .updater import update_all_skills
from .validator import fix_skill_frontmatter, lint_skills, validate_skill_file


def _cmd_init(args: argparse.Namespace) -> int:
    cfg = GatewayConfig()
    root_arg = args.root or args.archwindows
    if root_arg:
        aw = Path(root_arg).expanduser().resolve()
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


def _resolve_cli_spec(cfg: GatewayConfig, server: str, cwd: str | None):
    _, in_scope = resolve_mcp_scope(cfg, cwd=cwd)
    spec = in_scope.get(server)
    if spec is None:
        print(f"Server '{server}' not in scope. Available: {sorted(in_scope)}", file=sys.stderr)
    return spec


async def _tools_async(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    spec = _resolve_cli_spec(cfg, args.server, args.cwd)
    if spec is None:
        return 1
    idx = SkillGateIndex(cfg)
    pool = McpProxyPool(idx)
    try:
        all_tools, from_cache = await pool.list_tools(spec, refresh=args.refresh)
        matched = [t for t in all_tools if _match_tool(t, args.query)] if args.query else all_tools
        start = max(0, args.offset)
        sliced = matched[start : start + max(1, args.limit)]
        out_tools = (
            sliced
            if args.schema
            else [{"name": t["name"], "description": _compact_desc(t.get("description") or "")} for t in sliced]
        )
        print(
            json.dumps(
                {
                    "server": args.server,
                    "scope": spec.scope,
                    "from_cache": from_cache,
                    "total_tools": len(all_tools),
                    "matched_tools": len(matched),
                    "returned": len(out_tools),
                    "offset": start,
                    "has_more": start + len(out_tools) < len(matched),
                    "tools": out_tools,
                },
                indent=2,
                ensure_ascii=False,
            )
        )
    finally:
        await pool.close_all()
    return 0


async def _schema_async(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    spec = _resolve_cli_spec(cfg, args.server, args.cwd)
    if spec is None:
        return 1
    idx = SkillGateIndex(cfg)
    pool = McpProxyPool(idx)
    try:
        all_tools, from_cache = await pool.list_tools(spec, refresh=args.refresh)
        by_name = {t["name"]: t for t in all_tools}
        schemas = []
        missing = []
        for name in args.tools:
            found = by_name.get(name)
            if found is not None:
                schemas.append(found)
            else:
                missing.append(name)
        payload = {
            "server": args.server,
            "scope": spec.scope,
            "from_cache": from_cache,
            "schemas": schemas,
            "missing": missing,
        }
        if missing:
            payload["suggestions"] = {
                m: [t["name"] for t in all_tools if _match_tool(t, m) or m.lower() in t["name"].lower()][:5]
                for m in missing
            }
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 1 if missing else 0
    finally:
        await pool.close_all()


def _parse_cli_args(raw_args: str | None, args_file: str | None) -> dict:
    if args_file:
        raw_text = Path(args_file).expanduser().read_text(encoding="utf-8")
    elif raw_args is not None:
        raw_text = sys.stdin.read() if raw_args == "-" else raw_args
    else:
        return {}
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict):
        raise ValueError("Tool arguments must decode to a JSON object.")
    return parsed


async def _call_async(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    spec = _resolve_cli_spec(cfg, args.server, args.cwd)
    if spec is None:
        return 1
    try:
        parsed_args = _parse_cli_args(args.args, args.args_file)
    except (OSError, ValueError) as exc:
        print(f"Invalid tool arguments: {exc}", file=sys.stderr)
        return 1

    idx = SkillGateIndex(cfg)
    pool = McpProxyPool(idx)
    try:
        result = await pool.call_tool(spec, args.tool, parsed_args)
    finally:
        await pool.close_all()

    if args.raw:
        for block in result.get("content", []):
            if isinstance(block, dict) and block.get("type") == "text":
                print(block.get("text", ""))
            else:
                print(json.dumps(block, ensure_ascii=False))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    return 1 if result.get("isError") else 0


async def _resources_async(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    spec = _resolve_cli_spec(cfg, args.server, args.cwd)
    if spec is None:
        return 1
    idx = SkillGateIndex(cfg)
    pool = McpProxyPool(idx)
    try:
        data = await pool.list_resources(spec)
    finally:
        await pool.close_all()

    cap = max(1, args.limit)
    if args.query:
        q_low = args.query.lower()
        data["resources"] = [
            r
            for r in data["resources"]
            if q_low in (r.get("uri", "") + " " + r.get("name", "") + " " + r.get("description", "")).lower()
        ]
        data["templates"] = [
            t
            for t in data["templates"]
            if q_low in (t.get("uriTemplate", "") + " " + t.get("name", "") + " " + t.get("description", "")).lower()
        ]
    data["resources"] = data["resources"][:cap]
    data["templates"] = data["templates"][:cap]
    print(json.dumps(data, indent=2, ensure_ascii=False))
    return 0


async def _read_resource_async(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    spec = _resolve_cli_spec(cfg, args.server, args.cwd)
    if spec is None:
        return 1
    idx = SkillGateIndex(cfg)
    pool = McpProxyPool(idx)
    try:
        result = await pool.read_resource(spec, args.uri)
    finally:
        await pool.close_all()

    if args.raw:
        for item in result.get("contents", []):
            if isinstance(item, dict) and "text" in item:
                print(item["text"])
            else:
                print(json.dumps(item, ensure_ascii=False))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))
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


def _cmd_update(cfg: GatewayConfig, args: argparse.Namespace) -> int:
    result = update_all_skills(
        cfg,
        dry_run=args.dry_run,
        only_skills=args.skill,
        update_toggle_index=not args.no_toggle_index,
    )
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="skillgate", description="Cross-harness unified Skill + MCP lazy gateway")
    parser.add_argument("--config", help="Optional path to skillgate config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Write ~/.config/skillgate/config.json")
    p_init.add_argument("--root", help="Root directory containing skills/, skills-optional/, and optional mcp-catalog.json")
    p_init.add_argument("--archwindows", help=argparse.SUPPRESS)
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

    p_tools = sub.add_parser("tools", help="List tools for an in-scope MCP server (compact by default)")
    p_tools.add_argument("server")
    p_tools.add_argument("--cwd", default=None)
    p_tools.add_argument("--query", default=None)
    p_tools.add_argument("--schema", action="store_true", help="Include full inputSchema for each tool")
    p_tools.add_argument("--refresh", action="store_true")
    p_tools.add_argument("--limit", type=int, default=50)
    p_tools.add_argument("--offset", type=int, default=0)

    p_schema = sub.add_parser("schema", help="Print full inputSchema for specific MCP tool(s)")
    p_schema.add_argument("server")
    p_schema.add_argument("tools", nargs="+")
    p_schema.add_argument("--cwd", default=None)
    p_schema.add_argument("--refresh", action="store_true")

    p_call = sub.add_parser("call", help="Execute an MCP tool from the shell (pipeable with --raw)")
    p_call.add_argument("server")
    p_call.add_argument("tool")
    p_call.add_argument("--args", default=None, help="JSON object string or '-' to read from stdin")
    p_call.add_argument("--args-file", default=None, help="Path to JSON file containing tool arguments")
    p_call.add_argument("--cwd", default=None)
    p_call.add_argument("--raw", action="store_true", help="Print text content blocks directly for piping")

    p_resources = sub.add_parser("resources", help="List resources and templates for an in-scope MCP server")
    p_resources.add_argument("server")
    p_resources.add_argument("--cwd", default=None)
    p_resources.add_argument("--query", default=None)
    p_resources.add_argument("--limit", type=int, default=50)

    p_read_res = sub.add_parser("read-resource", help="Read a resource URI from an in-scope MCP server")
    p_read_res.add_argument("server")
    p_read_res.add_argument("uri")
    p_read_res.add_argument("--cwd", default=None)
    p_read_res.add_argument("--raw", action="store_true", help="Print text contents directly for piping")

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

    p_update = sub.add_parser("update", help="Scan installed skills and update tracked repos from upstream git")
    p_update.add_argument("--dry-run", action="store_true", help="Preview updates without modifying files")
    p_update.add_argument("--skill", nargs="+", default=None, help="Limit update to specific skill name(s)")
    p_update.add_argument("--no-toggle-index", action="store_true", help="Skip running skills_toggle.py index")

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
    if args.command == "tools":
        return asyncio.run(_tools_async(cfg, args))
    if args.command == "schema":
        return asyncio.run(_schema_async(cfg, args))
    if args.command == "call":
        return asyncio.run(_call_async(cfg, args))
    if args.command == "resources":
        return asyncio.run(_resources_async(cfg, args))
    if args.command == "read-resource":
        return asyncio.run(_read_resource_async(cfg, args))
    if args.command == "eval":
        return _cmd_eval(cfg, args)
    if args.command == "install":
        return _cmd_install(cfg, args)
    if args.command == "update":
        return _cmd_update(cfg, args)
    if args.command == "lint":
        return _cmd_lint(cfg, args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
