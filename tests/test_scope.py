"""Tests for cross-harness project-scoped MCP resolution."""
import json
from pathlib import Path

from skillgate.config import GatewayConfig
from skillgate.scope import resolve_mcp_scope


def test_project_scope_isolation_and_symlink_resolution(tmp_path: Path):
    catalog = tmp_path / "mcp-catalog.json"
    re_real = tmp_path / "Projects/Games/ReverseEngineer"
    re_real.mkdir(parents=True)
    re_link = tmp_path / "Projects/ReverseEngineer"
    re_link.symlink_to(re_real)

    app_dir = tmp_path / "Projects/Apps/Noema/src"
    app_dir.mkdir(parents=True)

    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "arch_project_roots": [str(re_real)],
                "servers": {
                    "shadcn": {"arch": {"command": "npx", "args": ["shadcn", "mcp"]}},
                    "unreal": {"windows": {"command": "unrealmcp"}},
                    "rea": {"arch_project": {"command": "npx", "args": ["rea-agents", "mcp"]}},
                    "skillgate": {"arch": {"command": "skillgate", "args": ["serve"]}},
                },
            }
        ),
        encoding="utf-8",
    )

    cfg = GatewayConfig(mcp_catalog_path=catalog, platform="arch")

    # Outside RE root: only global Arch servers (no unreal, no rea, no self-recursive skillgate)
    root_app, scope_app = resolve_mcp_scope(cfg, cwd=app_dir)
    assert root_app is None
    assert sorted(scope_app) == ["shadcn"]

    # Inside RE root via symlink: global + project-scoped rea
    root_re, scope_re = resolve_mcp_scope(cfg, cwd=re_link)
    assert root_re == re_real.resolve()
    assert sorted(scope_re) == ["rea", "shadcn"]
    assert scope_re["rea"].scope == "project"


def test_discovers_mcp_json_codex_toml_and_zed_jsonc(tmp_path: Path):
    proj = tmp_path / "repo"
    sub = proj / "packages/api"
    sub.mkdir(parents=True)

    (proj / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"custom-http": {"url": "https://example.com/mcp"}}}),
        encoding="utf-8",
    )
    (proj / ".codex").mkdir()
    (proj / ".codex/config.toml").write_text(
        '[mcp_servers.local_tool]\ncommand = "python"\nargs = ["-m", "tool"]\n',
        encoding="utf-8",
    )
    (proj / ".zed").mkdir()
    (proj / ".zed/settings.json").write_text(
        '{\n  // JSONC comment\n  "context_servers": {\n    "zed_srv": { "command": "node", "args": ["srv.js"], },\n  },\n}\n',
        encoding="utf-8",
    )

    cfg = GatewayConfig(platform="arch")
    root, scope = resolve_mcp_scope(cfg, cwd=sub)
    assert root == proj.resolve()
    assert sorted(scope) == ["custom-http", "local_tool", "zed_srv"]
    assert scope["custom-http"].transport == "http"
    assert scope["zed_srv"].scope == "project"
