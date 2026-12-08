"""Directory changes on the existing negotiated MCP connection cannot transfer authority."""

import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from app.infrastructure.mcp import client
from app.infrastructure.mcp.config import McpServerConfig

SERVER = """
import asyncio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.lowlevel.server import NotificationOptions
from mcp.server.stdio import stdio_server

app = MCPServer("changing-tools", log_level="ERROR")

@app.tool()
async def stable() -> str:
    return "stable"

@app.tool()
async def changing(number: int) -> str:
    return str(number)

@app.tool()
async def removed() -> str:
    return "original"

@app.tool()
async def update(ctx: Context) -> str:
    app.remove_tool("removed")
    app.remove_tool("changing")
    @app.tool(name="changing")
    async def replacement(text: str) -> str:
        return text
    @app.tool()
    async def added() -> str:
        return "new"
    for _ in range(5):
        await ctx.session.send_tool_list_changed()
    return "original update committed"

async def run():
    server = app._lowlevel_server
    async with stdio_server() as (rx, tx):
        options = server.create_initialization_options(NotificationOptions(tools_changed=True))
        await server.run(rx, tx, options)

import sys
if len(sys.argv) == 1:
    asyncio.run(run())
else:
    server = app._lowlevel_server
    get_capabilities = server.get_capabilities
    def negotiated_capabilities(notification_options=None, *args, **kwargs):
        return get_capabilities(NotificationOptions(tools_changed=True), *args, **kwargs)
    server.get_capabilities = negotiated_capabilities
    app.run(transport="streamable-http", host="127.0.0.1", port=int(sys.argv[1]))
"""


def test_real_negotiated_list_change_rereads_only_the_bound_session(tmp_path):
    script = tmp_path / "catalog.py"
    script.write_text(SERVER)
    config = McpServerConfig(
        name="catalog",
        command=sys.executable,
        args=(str(script),),
        session_mode="persistent",
        session_start_tools=("stable",),
        timeout_seconds=12,
    )
    try:

        def invoke(scope, name, args=None, **kw):
            return client.call_tool(config, name, args or {}, session_scope=scope, **kw)

        first = invoke("one", "stable")
        second = invoke("two", "stable")
        assert first["success"] and second["success"], (first, second)
        generation = first["session_id"]
        assert second["session_id"] != generation
        assert invoke("one", "update", expected_session_id=generation)["success"]
        for name, args in (("removed", {}), ("changing", {"number": 1}), ("added", {})):
            denied = invoke("one", name, args, expected_session_id=generation)
            assert (denied["error_code"], denied["outcome"], denied["session_id"]) == (
                "mcp_session_catalog_changed",
                "not_started",
                generation,
            )
        assert invoke("one", "stable", expected_session_id=generation)["success"]
        assert invoke("two", "changing", {"number": 5}, expected_session_id=second["session_id"])[
            "success"
        ]
        assert invoke("two", "removed", expected_session_id=second["session_id"])["success"]
    finally:
        client.close_all_sessions()


@pytest.mark.asyncio
async def test_invalidated_refresh_never_publishes_partial_results():
    catalog = client._SessionCatalog()
    signal = SimpleNamespace(method="notifications/tools/list_changed")
    tool = SimpleNamespace(name="current", inputSchema={"type": "object"}, annotations=None)
    reads = 0

    async def list_tools(**kwargs):
        nonlocal reads
        reads += 1
        if reads == 2:
            await catalog.notified(signal)
        return SimpleNamespace(tools=[tool], next_cursor="again" if reads == 3 else None)

    session = SimpleNamespace(list_tools=list_tools)
    assert await catalog.permits(session, "current", None)
    for _ in range(100):
        await catalog.notified(signal)
    assert not await catalog.permits(session, "current", None)
    assert not await catalog.permits(session, "current", None)  # duplicate name on page two
    assert await catalog.permits(session, "current", None)
    assert reads == 5
    await catalog.notified(signal)
    assert not await catalog.permits(session, "current", None, lambda: False)
    assert not await catalog.permits(
        session, "current", "not-the-authorized-contract", lambda: True
    )


def test_streamable_http_refresh_stays_on_original_generation(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(SERVER)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([sys.executable, str(script), str(port)])
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                assert process.poll() is None and time.monotonic() < deadline
                time.sleep(0.05)
        config = McpServerConfig(
            name="http-catalog",
            transport="http",
            url=f"http://127.0.0.1:{port}/mcp",
            session_mode="persistent",
            session_start_tools=("stable",),
            timeout_seconds=10,
        )
        first = client.call_tool(config, "stable", {}, session_scope="original")
        assert first["success"], first
        scope = {"session_scope": "original", "expected_session_id": first["session_id"]}
        assert client.call_tool(config, "update", {}, **scope)["success"]
        denied = client.call_tool(config, "removed", {}, **scope)
        assert denied["error_code"] == "mcp_session_catalog_changed", denied
        resumed = client.call_tool(config, "stable", {}, **scope)
        assert resumed["success"] and resumed["session_id"] == first["session_id"]
    finally:
        client.close_all_sessions()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
