"""Tests for cross-harness project-scoped and exclusive game-engine MCP resolution."""
import json
from pathlib import Path

from skillgate.config import GatewayConfig
from skillgate.scope import resolve_mcp_scope, resolve_mcp_scope_detailed


def test_project_scope_isolation_and_symlink_resolution(tmp_path: Path):
    catalog = tmp_path / "mcp-catalog.json"
    re_real = tmp_path / "Projects/Games/ReverseEngineer"
    re_real.mkdir(parents=True)
    re_link = tmp_path / "Projects/ReverseEngineer"
    try:
        re_link.symlink_to(re_real, target_is_directory=True)
    except OSError:
        import _winapi
        _winapi.CreateJunction(str(re_real), str(re_link))

    app_dir = tmp_path / "Projects/Apps/ExampleApp/src"
    app_dir.mkdir(parents=True)

    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "arch_project_roots": [str(re_real)],
                "servers": {
                    "shadcn": {"arch": {"command": "npx", "args": ["shadcn", "mcp"]}},
                    "unreal": {"windows_project": {"command": "unrealmcp"}},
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


def test_windows_mutually_exclusive_engine_and_process_detection(tmp_path: Path):
    catalog = tmp_path / "mcp-catalog.json"
    re_dir = tmp_path / "Projects/Games/ReverseEngineer"
    re_dir.mkdir(parents=True)
    (re_dir / "game.uproject").write_text("{}", encoding="utf-8")

    unreal_dir = tmp_path / "Projects/Games/MyUnrealGame"
    unreal_dir.mkdir(parents=True)
    (unreal_dir / "MyUnrealGame.uproject").write_text("{}", encoding="utf-8")

    unity_dir = tmp_path / "Projects/Games/MyUnityGame"
    (unity_dir / "ProjectSettings").mkdir(parents=True)
    (unity_dir / "ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 2022.3", encoding="utf-8")
    (unity_dir / "Stray.uproject").write_text("{}", encoding="utf-8")

    roblox_dir = tmp_path / "Projects/Games/Roblox"
    roblox_dir.mkdir(parents=True)
    (roblox_dir / "default.project.json").write_text("{}", encoding="utf-8")

    web_dir = tmp_path / "Projects/Apps/ExampleApp"
    web_dir.mkdir(parents=True)

    catalog.write_text(
        json.dumps(
            {
                "version": 1,
                "windows_project_roots": [str(re_dir)],
                "profiles": {
                    "unreal": ["unreal"],
                    "unity": ["unity"],
                    "roblox": ["Roblox_Studio"],
                    "re": ["rea", "ghidra", "ida"],
                },
                "servers": {
                    "shadcn": {"windows": {"command": "npx", "args": ["shadcn", "mcp"]}},
                    "unreal": {"windows_project": {"command": "unrealmcp"}},
                    "Roblox_Studio": {"windows_project": {"command": "cmd.exe"}},
                    "rea": {"windows_project": {"command": "node", "args": ["rea.mjs"]}},
                    "ghidra": {"windows_project": {"command": "uv"}},
                    "ida": {"windows_project": {"command": "uvx"}},
                },
            }
        ),
        encoding="utf-8",
    )
    cfg = GatewayConfig(mcp_catalog_path=catalog, platform="windows")

    # Unreal folder -> ONLY unreal + global shadcn
    _, prof_u, sc_u = resolve_mcp_scope_detailed(cfg, cwd=unreal_dir, process_detector=set)
    assert prof_u == ["unreal"]
    assert sorted(sc_u) == ["shadcn", "unreal"]

    # Roblox folder -> ONLY Roblox_Studio + global shadcn
    _, prof_r, sc_r = resolve_mcp_scope_detailed(cfg, cwd=roblox_dir, process_detector=set)
    assert prof_r == ["roblox"]
    assert sorted(sc_r) == ["Roblox_Studio", "shadcn"]

    # Unity folder (even with stray .uproject) -> unity profile, NOT unreal or Roblox_Studio
    _, prof_un, sc_un = resolve_mcp_scope_detailed(cfg, cwd=unity_dir, process_detector=set)
    assert prof_un == ["unity"]
    assert sorted(sc_un) == ["shadcn"]

    # RE folder (even with .uproject inside) -> ONLY re servers, NOT unreal
    _, prof_re, sc_re = resolve_mcp_scope_detailed(cfg, cwd=re_dir, process_detector=set)
    assert prof_re == ["re"]
    assert sorted(sc_re) == ["ghidra", "ida", "rea", "shadcn"]

    # Web app folder with no running editor -> ONLY global shadcn
    _, prof_w, sc_w = resolve_mcp_scope_detailed(cfg, cwd=web_dir, process_detector=set)
    assert prof_w == []
    assert sorted(sc_w) == ["shadcn"]

    # Web app folder with RobloxStudioBeta.exe running -> auto-enables ONLY Roblox_Studio
    _, prof_proc, sc_proc = resolve_mcp_scope_detailed(
        cfg, cwd=web_dir, process_detector=lambda: {"RobloxStudioBeta.exe"}
    )
    assert prof_proc == ["roblox"]
    assert sorted(sc_proc) == ["Roblox_Studio", "shadcn"]
