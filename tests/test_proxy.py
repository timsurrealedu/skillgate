"""Integration test for McpProxyPool against a real stdio FastMCP child server."""
import json
from pathlib import Path
import sys

import pytest

from skillgate.config import GatewayConfig, McpServerSpec
from skillgate.index import SkillGateIndex
from skillgate.proxy import McpProxyPool
from skillgate.server import create_server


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

NO_RESOURCES_SERVER_CODE = """
try:
    from mcp.server.mcpserver import MCPServer
except ImportError:
    from mcp.server.fastmcp import FastMCP as MCPServer

mcp = MCPServer("tools_only")

@mcp.tool()
def ping() -> str:
    \"\"\"Return pong.\"\"\"
    return "pong"

if __name__ == "__main__":
    mcp.run()
"""


@pytest.mark.asyncio
async def test_lazy_stdio_proxy_list_cache_call_and_resources(tmp_path: Path):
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

    cfg = GatewayConfig(db_path=tmp_path / "index.db")
    idx = SkillGateIndex(cfg)
    pool = McpProxyPool(idx)

    spec = McpServerSpec(
        name="dummy_math",
        scope="project",
        source=str(srv_script),
        command=sys.executable,
        args=(str(srv_script),),
    )

    try:
        # Must be lazy before first call
        assert pool.warm_servers() == []

        tools, from_cache = await pool.list_tools(spec)
        assert from_cache is False
        assert sorted(t["name"] for t in tools) == ["add", "big_blob"]
        assert pool.warm_servers() == ["dummy_math"]

        # Second list_tools must hit SQLite cache
        cached_tools, from_cache_2 = await pool.list_tools(spec)
        assert from_cache_2 is True
        assert sorted(t["name"] for t in cached_tools) == ["add", "big_blob"]

        # Cached tool must stay hidden outside scope and be searchable inside proj_dir
        assert idx.stats()["cached_tools"] == 2
        assert [r for r in idx.search_mcp("add integers", limit=5) if r["kind"] == "mcp_tool"] == []
        mcp_hits = [r for r in idx.search_mcp("add integers", cwd=proj_dir, limit=5) if r["kind"] == "mcp_tool"]
        assert mcp_hits and mcp_hits[0]["tool"] == "add"

        # Forward real tool call over stdio
        result = await pool.call_tool(spec, "add", {"a": 7, "b": 5})
        assert result["isError"] is False
        assert any("12" in block.get("text", "") for block in result["content"])

        # Resources listing and reading
        res_list = await pool.list_resources(spec)
        assert res_list["supported"] is True
        uris = {r["uri"] for r in res_list["resources"]}
        assert "dummy://info/readme" in uris

        res_read = await pool.read_resource(spec, "dummy://info/readme")
        assert res_read["contents"][0]["text"] == "Dummy Math MCP Server"
    finally:
        await pool.close_all()
        assert pool.warm_servers() == []


@pytest.mark.asyncio
async def test_list_resources_graceful_when_unsupported(tmp_path: Path):
    srv_script = tmp_path / "tools_only.py"
    srv_script.write_text(NO_RESOURCES_SERVER_CODE, encoding="utf-8")
    cfg = GatewayConfig(db_path=tmp_path / "index.db")
    pool = McpProxyPool(SkillGateIndex(cfg))
    spec = McpServerSpec(
        name="tools_only",
        scope="project",
        source=str(srv_script),
        command=sys.executable,
        args=(str(srv_script),),
    )
    try:
        res_list = await pool.list_resources(spec)
        assert res_list["server"] == "tools_only"
        assert res_list["resources"] == []
        assert isinstance(res_list["supported"], bool)
    finally:
        await pool.close_all()


def test_create_server_registers_nine_tools(tmp_path: Path):
    srv = create_server(GatewayConfig(db_path=tmp_path / "srv.db"))
    assert srv.name == "skillgate_mcp"
    tool_names = {t.name for t in srv._tool_manager.list_tools()}
    assert tool_names == {
        "search_capabilities",
        "load_skill",
        "session_skills",
        "list_mcp_tools",
        "get_mcp_tool_schema",
        "call_mcp_tool",
        "list_mcp_resources",
        "read_mcp_resource",
        "gateway_status",
    }
