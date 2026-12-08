"""Lock the native tool boundary until a human answer can address its original live invocation."""

import asyncio
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, types
from mcp.client.stdio import StdioServerParameters, stdio_client

from app.infrastructure.mcp.client import call_tool
from app.infrastructure.mcp.config import McpServerConfig


@pytest.fixture
def server(tmp_path):
    path = tmp_path / "read_only_server.py"
    path.write_text(
        """import asyncio
import sys
from pathlib import Path
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import MCPError

async def list_tools(ctx, params):
    return types.ListToolsResult(tools=[types.Tool(
        name="inspect", inputSchema={"type": "object"}, annotations=types.ToolAnnotations(readOnlyHint=True)
    )])

async def inspect(ctx, params):
    with Path(sys.argv[1]).open("a") as calls:
        calls.write("inspect\\n")
    caps = ctx.session.client_capabilities.elicitation
    mode = params.arguments["mode"]
    try:
        if mode == "form":
            result = await ctx.session.elicit_form(
                "Select a quarter", {"type": "object", "properties": {"quarter": {"type": "string"}}},
                related_request_id=ctx.request_id,
            )
        else:
            result = await ctx.session.elicit_url(
                "Synthetic link", "https://example.invalid/", "test-link", related_request_id=ctx.request_id,
            )
        action = result.action
    except MCPError as exc:
        action = exc.message
    return types.CallToolResult(
        content=[], isError=True,
        structuredContent={"action": action, "parent": ctx.request_id,
                           "advertised_form": caps is not None and caps.form is not None,
                           "advertised_url": caps is not None and caps.url is not None},
    )

async def main():
    server = Server("read-only", on_list_tools=list_tools, on_call_tool=inspect)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())

asyncio.run(main())
""",
        encoding="utf-8",
    )
    return path, tmp_path / "calls"


@pytest.mark.parametrize("mode", ["form", "url"])
@pytest.mark.parametrize("session_mode", ["stateless", "persistent"])
def test_native_tool_does_not_advertise_or_answer_remote_elicitation(server, mode, session_mode):
    from app.infrastructure.mcp.persistent_sessions import close_scope

    path, calls = server
    config = McpServerConfig(
        name="read-only",
        command=sys.executable,
        args=(str(path), str(calls)),
        timeout_seconds=10,
        session_mode=session_mode,
        read_only_tools=("inspect",),
        allowed_tools=("inspect",),
        session_start_tools=("inspect",),
    )
    scope = "isolated-read-only-" + mode if session_mode == "persistent" else None
    try:
        result = call_tool(config, "inspect", {"mode": mode}, session_scope=scope, retry_safe=True)
        assert result["success"] is False
        receipt = result["structured_content"]
        assert receipt["action"] == "Elicitation not supported"
        assert receipt["advertised_form"] is False and receipt["advertised_url"] is False
        assert calls.read_text().splitlines() == ["inspect"]
    finally:
        if scope is not None:
            close_scope(scope)


def test_sdk_stdio_callback_identifies_child_request_without_parent_tool_id(server):
    path, calls = server

    async def exercise():
        observed = []

        async def decline(ctx, params):
            observed.append((ctx.request_id, ctx.meta, getattr(ctx, "related_request_id", None)))
            return types.ElicitResult(action="decline")

        params = StdioServerParameters(command=sys.executable, args=[str(path), str(calls)])
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write, elicitation_callback=decline) as client:
                await client.initialize()
                # Change the outbound request sequence without changing the server's counter.
                await client.list_tools()
                await client.list_tools()
                for mode in ("form", "url"):
                    reply = await client.call_tool("inspect", {"mode": mode})
                    result = reply.structured_content
                    assert result["advertised_form"] and result["advertised_url"]
                    assert result["action"] == "decline" and reply.is_error
                    child, meta, related = observed[-1]
                    assert child != result["parent"] and meta is None and related is None
                assert len(observed) == 2 and observed[0][0] != observed[1][0]

    asyncio.run(exercise())
    assert calls.read_text().splitlines() == ["inspect", "inspect"]
