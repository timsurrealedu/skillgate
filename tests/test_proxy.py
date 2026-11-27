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

if __name__ == "__main__":
    mcp.run()
"""


@pytest.mark.asyncio
async def test_lazy_stdio_proxy_list_cache_and_call(tmp_path: Path):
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
        assert [t["name"] for t in tools] == ["add"]
        assert pool.warm_servers() == ["dummy_math"]

        # Second list_tools must hit SQLite cache
        cached_tools, from_cache_2 = await pool.list_tools(spec)
        assert from_cache_2 is True
        assert [t["name"] for t in cached_tools] == ["add"]

        # Cached tool must stay hidden outside scope and be searchable inside proj_dir
        assert idx.stats()["cached_tools"] == 1
        assert [r for r in idx.search_mcp("add integers", limit=5) if r["kind"] == "mcp_tool"] == []
        mcp_hits = [r for r in idx.search_mcp("add integers", cwd=proj_dir, limit=5) if r["kind"] == "mcp_tool"]
        assert mcp_hits and mcp_hits[0]["tool"] == "add"

        # Forward real tool call over stdio
        result = await pool.call_tool(spec, "add", {"a": 7, "b": 5})
        assert result["isError"] is False
        assert any("12" in block.get("text", "") for block in result["content"])
    finally:
        await pool.close_all()
        assert pool.warm_servers() == []


def test_create_server_registers_five_tools(tmp_path: Path):
    srv = create_server(GatewayConfig(db_path=tmp_path / "srv.db"))
    assert srv.name == "skillgate_mcp"
