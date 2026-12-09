"""Tests for progressive MCP schemas, output spill guard, session pinning, CLI, and meta-skills."""
import json
from pathlib import Path
import sys

import pytest

from skillgate.cli import main as cli_main
from skillgate.config import GatewayConfig, SkillDirSpec, save_config
from skillgate.index import SkillGateIndex
from skillgate.server import create_server
from skillgate.validator import validate_skill_file

DUMMY_SERVER_CODE = """
try:
    from mcp.server.mcpserver import MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as MCPServer

mcp = MCPServer("dummy_math")

@mcp.tool()
def add(a: int, b: int) -> int:
    \"\"\"Add two integers together.\"\"\"
    return a + b

@mcp.tool()
def big_blob(size: int) -> str:
    \"\"\"Return a large repeated string of x characters.\"\"\"
    return "x" * size

@mcp.resource("dummy://info/readme")
def readme() -> str:
    \"\"\"Return dummy readme text.\"\"\"
    return "Dummy Math MCP Server"

@mcp.resource("dummy://info/big")
def big_resource() -> str:
    \"\"\"Return a large resource payload.\"\"\"
    return "R" * 5000

if __name__ == "__main__":
    mcp.run()
"""


def _setup_workspace(tmp_path: Path) -> tuple[GatewayConfig, Path, Path]:
    srv_script = tmp_path / "dummy_mcp.py"
    srv_script.write_text(DUMMY_SERVER_CODE, encoding="utf-8")

    proj_dir = tmp_path / "proj"
    proj_dir.mkdir()
    (proj_dir / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "dummy_math": {
                        "command": sys.executable,
                        "args": [str(srv_script)],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    opt_dir = tmp_path / "skills-optional"
    supa_dir = opt_dir / "supabase"
    supa_dir.mkdir(parents=True)
    (supa_dir / "SKILL.md").write_text(
        "---\nname: supabase\ndescription: Postgres and RLS helper.\n---\n# Supabase\n",
        encoding="utf-8",
    )

    cfg = GatewayConfig(
        skill_dirs=[SkillDirSpec(opt_dir, status="optional")],
        db_path=tmp_path / "cache/index.db",
    )
    SkillGateIndex(cfg).rebuild_skills()
    cfg_path = save_config(cfg, tmp_path / "config.json")
    return cfg, proj_dir, cfg_path


async def _call_server_tool(srv, name: str, args: dict) -> dict:
    res = await srv.call_tool(name, args)
    # FastMCP returns a CallToolResult (or list of blocks depending on version)
    blocks = getattr(res, "content", res)
    text = blocks[0].text
    return json.loads(text)


@pytest.mark.asyncio
async def test_progressive_schemas_output_spill_and_session_pinning(tmp_path: Path):
    cfg, proj_dir, _ = _setup_workspace(tmp_path)
    srv = create_server(cfg)

    try:
        # 1. list_mcp_tools defaults to compact summaries (no inputSchema)
        listed = await _call_server_tool(
            srv, "list_mcp_tools", {"server": "dummy_math", "cwd": str(proj_dir)}
        )
        assert listed["total_tools"] == 2
        assert listed["matched_tools"] == 2
        assert all("inputSchema" not in t for t in listed["tools"])
        assert "hint" in listed

        # Filtering + include_schema=True
        filtered = await _call_server_tool(
            srv,
            "list_mcp_tools",
            {"server": "dummy_math", "cwd": str(proj_dir), "query": "add", "include_schema": True},
        )
        assert [t["name"] for t in filtered["tools"]] == ["add"]
        assert "inputSchema" in filtered["tools"][0]

        # 2. get_mcp_tool_schema returns full schema for requested tools + missing suggestions
        schema_res = await _call_server_tool(
            srv,
            "get_mcp_tool_schema",
            {"server": "dummy_math", "tools": ["add", "ad"], "cwd": str(proj_dir)},
        )
        assert [s["name"] for s in schema_res["schemas"]] == ["add"]
        assert "inputSchema" in schema_res["schemas"][0]
        assert schema_res["missing"] == ["ad"]
        assert "add" in schema_res["suggestions"]["ad"]

        # 3. call_mcp_tool small verbatim vs large spill-to-file
        small = await _call_server_tool(
            srv,
            "call_mcp_tool",
            {"server": "dummy_math", "tool": "add", "arguments": {"a": 3, "b": 4}, "cwd": str(proj_dir)},
        )
        assert "saved_path" not in small
        assert any("7" in b.get("text", "") for b in small["content"])

        big = await _call_server_tool(
            srv,
            "call_mcp_tool",
            {
                "server": "dummy_math",
                "tool": "big_blob",
                "arguments": {"size": 20_000},
                "cwd": str(proj_dir),
                "max_chars": 2000,
            },
        )
        assert big["truncated"] is True
        assert big["total_chars"] == 20_000
        saved = Path(big["saved_path"])
        assert saved.is_file()
        assert len(saved.read_text(encoding="utf-8")) == 20_000
        assert big["preview_head"]
        assert big["preview_tail"]

        # 4. list_mcp_resources and read_mcp_resource (with spill)
        resources = await _call_server_tool(
            srv, "list_mcp_resources", {"server": "dummy_math", "cwd": str(proj_dir)}
        )
        assert any(r["uri"] == "dummy://info/readme" for r in resources["resources"])

        small_res = await _call_server_tool(
            srv,
            "read_mcp_resource",
            {"server": "dummy_math", "uri": "dummy://info/readme", "cwd": str(proj_dir)},
        )
        assert small_res["contents"][0]["text"] == "Dummy Math MCP Server"

        big_res = await _call_server_tool(
            srv,
            "read_mcp_resource",
            {
                "server": "dummy_math",
                "uri": "dummy://info/big",
                "cwd": str(proj_dir),
                "max_chars": 1000,
            },
        )
        assert big_res["truncated"] is True
        assert Path(big_res["saved_path"]).read_text(encoding="utf-8") == "R" * 5000

        # 5. Session skill pinning without moving files on disk
        loaded = await _call_server_tool(
            srv, "load_skill", {"name": "supabase", "pin": True, "reason": "DB migration"}
        )
        assert loaded["pinned"] is True
        assert loaded["session_pinned_skills"] == ["supabase"]
        assert (tmp_path / "skills-optional/supabase/SKILL.md").is_file()

        status = await _call_server_tool(srv, "gateway_status", {"cwd": str(proj_dir)})
        assert [p["name"] for p in status["pinned_skills"]] == ["supabase"]
        assert status["spill_dir"].endswith("outputs")

        unpinned = await _call_server_tool(
            srv, "session_skills", {"action": "unpin", "name": "supabase"}
        )
        assert unpinned["removed"] is True
        assert unpinned["pinned_skills"] == []
    finally:
        await srv._skillgate_pool.close_all()


def test_cli_tools_schema_call_and_resources(tmp_path: Path, capsys):
    _, proj_dir, cfg_path = _setup_workspace(tmp_path)

    rc = cli_main(["--config", str(cfg_path), "tools", "dummy_math", "--cwd", str(proj_dir)])
    assert rc == 0
    tools_out = json.loads(capsys.readouterr().out)
    assert len(tools_out["tools"]) == 2
    assert all("inputSchema" not in t for t in tools_out["tools"])

    rc = cli_main(["--config", str(cfg_path), "schema", "dummy_math", "add", "--cwd", str(proj_dir)])
    assert rc == 0
    schema_out = json.loads(capsys.readouterr().out)
    assert schema_out["schemas"][0]["name"] == "add"
    assert "inputSchema" in schema_out["schemas"][0]

    rc = cli_main(
        [
            "--config",
            str(cfg_path),
            "call",
            "dummy_math",
            "add",
            "--cwd",
            str(proj_dir),
            "--args",
            '{"a":10,"b":15}',
            "--raw",
        ]
    )
    assert rc == 0
    assert "25" in capsys.readouterr().out

    rc = cli_main(["--config", str(cfg_path), "resources", "dummy_math", "--cwd", str(proj_dir)])
    assert rc == 0
    res_out = json.loads(capsys.readouterr().out)
    assert any(r["uri"] == "dummy://info/readme" for r in res_out["resources"])

    rc = cli_main(
        [
            "--config",
            str(cfg_path),
            "read-resource",
            "dummy_math",
            "dummy://info/readme",
            "--cwd",
            str(proj_dir),
            "--raw",
        ]
    )
    assert rc == 0
    assert "Dummy Math MCP Server" in capsys.readouterr().out


def test_bundled_meta_skills_are_valid():
    repo_root = Path(__file__).resolve().parents[1]
    for skill_name in ("skillgate", "use"):
        errs, _ = validate_skill_file(repo_root / "skill" / skill_name / "SKILL.md")
        assert errs == [], f"{skill_name} failed validation: {errs}"
