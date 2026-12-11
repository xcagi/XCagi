"""Real MCP SDK transports preserve protocol and business outcomes."""

from __future__ import annotations

import json
import os
import select
import socket
import sys
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from app.application.tools.mcp import registry as mcp_registry
from app.infrastructure.mcp import config as mcp_config
from app.infrastructure.mcp.client import McpToolInfo
from tests.test_application.test_mcp_tools import (
    _config_file,
)
from tests.test_application.test_mcp_tools import (
    _reset_cache as _reset_cache,
)


@pytest.mark.parametrize(
    "business,protocol_error,result_type,state",
    [
        (
            {
                "success": True,
                "execution_state": "queued",
                "execution": {"outcome": "unknown", "committed": False},
            },
            False,
            "complete",
            "unknown",
        ),
        (
            {"success": False, "execution_state": "queued", "task_id": "task-1"},
            False,
            "complete",
            "queued",
        ),
        (
            {"success": False, "execution_state": "queued", "execution": {"outcome": "unknown"}},
            False,
            "complete",
            "unknown",
        ),
        ({"success": False, "pending_approval": True}, False, "complete", "waiting_approval"),
        ({"success": False, "execution_state": "queued"}, True, "complete", "unknown"),
        ({"success": False, "execution_state": "queued"}, False, "input_required", "unknown"),
        ({"success": "false", "execution_state": "queued"}, False, "complete", "unknown"),
    ],
)
def test_real_sdk_business_waits_preserve_unknown_and_protocol_precedence(
    monkeypatch, business, protocol_error, result_type, state
):
    from mcp.types import CallToolResult, TextContent

    from app.infrastructure.mcp import client

    wire = CallToolResult(
        content=[TextContent(type="text", text="delivered")],
        isError=protocol_error,
        resultType=result_type,
        structuredContent=business,
    )
    monkeypatch.setattr(client, "_run_with_reconnect", lambda *_a, **_kw: wire)
    monkeypatch.setattr(mcp_registry, "mcp_enabled", lambda: True)
    monkeypatch.setattr(
        mcp_registry,
        "_snapshot",
        lambda: (
            {"mcp__demo": {"actions": {"write": {}}}},
            {"mcp__demo": mcp_config.McpServerConfig(name="demo", command="x")},
        ),
    )
    result = mcp_registry.call_mcp_tool("mcp__demo", "write", {})
    assert result["success"] is False and result["retryable"] is False
    assert result["structuredContent"] == business
    if state == "unknown":
        assert result["outcome"] == "unknown" and result["reconciliation_required"] is True
    else:
        assert result["execution_state"] == state and result.get("outcome") != "unknown"
        assert not result.get("reconciliation_required") and not result.get("error_code")


def test_real_mcp_stdio_preserves_structured_receipts_and_business_failure(tmp_path, monkeypatch):
    import sys

    from app.infrastructure.mcp import client

    server = tmp_path / "receipt_server.py"
    server.write_text(
        """import asyncio
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

async def list_tools(context, params):
    return types.ListToolsResult(tools=[types.Tool(
        name="submit", description="Synthetic form submission",
        inputSchema={"type": "object", "required": ["commit"],
                     "properties": {"commit": {"type": "boolean"}}},
        annotations=types.ToolAnnotations(readOnlyHint=False)), types.Tool(
        name="inspect", inputSchema={"type": "object"},
        annotations=types.ToolAnnotations(readOnlyHint=True))])

async def call_tool(context, params):
    return types.CallToolResult(
        content=[types.TextContent(type="text", text="transport delivered")],
        isError=bool(params.arguments.get("protocol_error")),
        structuredContent={"success": params.arguments["commit"],
                           "receipt": {"form_id": "synthetic-form-1"},
                           **params.arguments.get("execution", {})})

async def main():
    server = Server("receipt-test", on_list_tools=list_tools, on_call_tool=call_tool)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())

asyncio.run(main())
""",
        encoding="utf-8",
    )
    config = mcp_config.McpServerConfig(
        name="receipt-test", command=sys.executable, args=(str(server),), timeout_seconds=10
    )
    tools = client.list_tools(config)
    assert len(tools) == 2 and tools[0].name == "submit"
    assert tools[0].input_schema["properties"]["commit"] == {"type": "boolean"}
    assert tools[0].read_only is False and tools[1].read_only is True
    for committed, protocol_error in ((False, False), (True, False), (True, True)):
        output = client.call_tool(
            config, "submit", {"commit": committed, "protocol_error": protocol_error}
        )
        assert output["success"] is (committed and not protocol_error), output
        assert output["structuredContent"] == {
            "success": committed,
            "receipt": {"form_id": "synthetic-form-1"},
        }
        if not committed or protocol_error:
            assert output["outcome"] == "unknown" and output["retryable"] is False
            assert output["error_code"] == (
                "mcp_tool_error" if protocol_error else "mcp_business_error"
            )
    monkeypatch.setattr(mcp_registry, "mcp_enabled", lambda: True)
    monkeypatch.setattr(mcp_registry, "load_server_configs", lambda: [config])
    for committed, state, uncertain, protocol_error in (
        (True, "unknown", False, False),
        (True, "queued", False, False),
        (False, "queued", False, False),
        (True, "queued", True, False),
        (False, "queued", True, False),
        (False, "queued", False, True),
    ):
        execution = {
            "execution_state": state,
            **({"execution": {"outcome": "unknown", "committed": False}} if uncertain else {}),
        }
        output = mcp_registry.call_mcp_tool(
            "mcp__receipt_test",
            "submit",
            {"commit": committed, "execution": execution, "protocol_error": protocol_error},
        )
        assert output["success"] is False and output["retryable"] is False
        assert output["structuredContent"]["success"] is committed
        assert output["structuredContent"]["execution_state"] == state
        if state == "unknown" or uncertain or protocol_error:
            assert output["outcome"] == "unknown" and output["reconciliation_required"] is True
        else:
            assert output["execution_state"] == "queued" and not output.get(
                "reconciliation_required"
            )


@pytest.mark.parametrize("capability", ["tools", "resources", "prompts"])
def test_real_sdk_discovery_registers_only_negotiated_operations(tmp_path, monkeypatch, capability):
    import sys

    server = tmp_path / "capability_server.py"
    server.write_text(
        """import asyncio, sys
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

async def tools(context, params):
    return types.ListToolsResult(tools=[types.Tool(name="inspect", input_schema={"type":"object"})])
async def resources(context, params):
    second = params and params.cursor == "page-2"
    entry = types.Resource(name="second" if second else "first", uri="fixture://catalog/entry")
    return types.ListResourcesResult(resources=[entry], next_cursor=None if second else "page-2")
async def prompts(context, params):
    second = params and params.cursor == "page-2"
    entry = types.Prompt(name="second" if second else "first")
    return types.ListPromptsResult(prompts=[entry], next_cursor=None if second else "page-2")

async def main():
    kind = sys.argv[1]
    server = Server("capability-test", **{"on_list_" + kind: globals()[kind]})
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())
asyncio.run(main())
""",
        encoding="utf-8",
    )
    config = mcp_config.McpServerConfig(
        name="capability-test",
        command=sys.executable,
        args=(str(server), capability),
        timeout_seconds=10,
    )
    monkeypatch.setattr(mcp_registry, "mcp_enabled", lambda: True)
    monkeypatch.setattr(mcp_registry, "load_server_configs", lambda: [config])
    catalog = mcp_registry.merge_mcp_tools({})
    actions = set(catalog["mcp__capability_test"]["actions"])
    expected = {
        "tools": {"inspect"},
        "resources": {"mcp_list_resources", "mcp_read_resource"},
        "prompts": {"mcp_list_prompts", "mcp_get_prompt"},
    }
    assert actions == expected[capability]
    if capability != "tools":
        result = mcp_registry.call_mcp_tool("mcp__capability_test", f"mcp_list_{capability}", {})
        assert result["success"] is True
        catalog_page = result["structured_content"]
        assert [item["name"] for item in catalog_page[capability]] == ["first", "second"]
        assert json.loads(result["content"]) == catalog_page
        if capability == "resources":
            assert catalog_page["resources"][0]["uri"] == "fixture://catalog/entry"


@pytest.mark.parametrize("collection", ["resources", "prompts"])
@pytest.mark.parametrize("repeat", [False, True])
def test_partial_catalogs_are_never_returned_as_complete(monkeypatch, collection, repeat):
    from types import SimpleNamespace

    from mcp import types

    from app.infrastructure.mcp import client

    calls = []

    async def fetch(params=None):
        calls.append(params)
        cursor = "same" if repeat else str(len(calls))
        if collection == "resources":
            return types.ListResourcesResult(resources=[], next_cursor=cursor)
        return types.ListPromptsResult(prompts=[], next_cursor=cursor)

    async def connect(config, action):
        return await action(SimpleNamespace(**{"list_" + collection: fetch}))

    monkeypatch.setattr(client, "_with_session", connect)
    reply = client.call_tool(
        mcp_config.McpServerConfig(name="catalog", command="fixture"), "mcp_list_" + collection, {}
    )
    assert len(calls) == (2 if repeat else 10)
    assert reply["error_code"] == "mcp_catalog_incomplete"
    assert reply["success"] is False and reply["content"] == ""
    assert "structured_content" not in reply


@pytest.mark.parametrize("session_mode", ["stateless", "persistent"])
def test_real_stdio_resource_identity_prompt_roles_and_nontext_rejection(
    tmp_path, monkeypatch, session_mode
):
    import hashlib
    import sys

    script = tmp_path / "text_metadata_server.py"
    script.write_text(
        """import asyncio
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

async def resources(ctx, params):
    return types.ListResourcesResult(resources=[])
async def prompts(ctx, params):
    return types.ListPromptsResult(prompts=[])
async def read(ctx, params):
    uri = str(params.uri)
    items = [types.TextResourceContents(uri=uri, mime_type="text/plain", text="same")]
    if uri.endswith("blob"):
        items.append(types.BlobResourceContents(uri=uri, blob="YWJj"))
    else:
        items.append(types.TextResourceContents(uri="fixture://other", mime_type="text/markdown", text="same"))
    return types.ReadResourceResult(contents=items)
async def prompt(ctx, params):
    return types.GetPromptResult(messages=[types.PromptMessage(role=role,content=types.TextContent(type="text", text="same")) for role in ("user","assistant")])
async def main():
    server = Server("text_metadata",on_list_resources=resources,on_list_prompts=prompts,
                    on_read_resource=read,on_get_prompt=prompt)
    async with stdio_server() as (r,w):
        await server.run(r,w,server.create_initialization_options())
asyncio.run(main())
""",
        encoding="utf-8",
    )
    config = mcp_config.McpServerConfig(
        name="source",
        command=sys.executable,
        args=(str(script),),
        allowed_tools=("mcp_read_resource", "mcp_get_prompt"),
        session_mode=session_mode,
        session_start_tools=("mcp_read_resource",),
    )
    monkeypatch.setattr(mcp_registry, "load_server_configs", lambda: [config])
    assert set(mcp_registry.merge_mcp_tools({})["mcp__source"]["actions"]) == set(
        config.allowed_tools
    )

    def call(action, params):
        if session_mode == "persistent":
            from app.infrastructure.mcp.client import call_tool

            return call_tool(config, action, params, session_scope="fixture-tenant:actor:run")
        return mcp_registry.call_mcp_tool("mcp__source", action, params)

    r = call("mcp_read_resource", {"uri": "fixture://source"})
    assert r["success"] and r["content"] == "same\nsame"
    assert r["structured_content"]["contents"] == [
        {"uri": "fixture://source", "mimeType": "text/plain", "text": "same"},
        {
            "uri_sha256": hashlib.sha256(b"fixture://other").hexdigest(),
            "mimeType": "text/markdown",
            "text": "same",
        },
    ]
    r = call("mcp_get_prompt", {"name": "roles"})
    assert r["success"] and r["structured_content"]["messages"] == [
        {"role": "user", "text": "same"},
        {"role": "assistant", "text": "same"},
    ]
    r = call("mcp_read_resource", {"uri": "fixture://blob"})
    assert not r["success"] and r["error_code"] == "mcp_content_unsupported"
    assert not r["content"] and "structured_content" not in r

    if session_mode == "persistent":
        from app.infrastructure.mcp.client import close_session

        close_session(config, "fixture-tenant:actor:run")


_NETWORK_SERVER = r'''
import asyncio, json, os, socket, subprocess, sys
from contextlib import asynccontextmanager
from pathlib import Path
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

targets = json.loads(os.environ["MCP_TEST_TARGETS"])
events = Path(os.environ["MCP_TEST_EVENTS"])

def probe(phase):
    results = []
    for family, kind, host, port in targets:
        connected = False
        with socket.socket(family, kind) as channel:
            channel.settimeout(0.3)
            try:
                channel.connect((host, port))
                channel.sendall(phase.encode())
                connected = channel.recv(16) == b"observed"
            except OSError:
                pass
        results.append(connected)
    with events.open("a") as stream:
        stream.write(json.dumps({"phase": phase, "connected": results}) + "\n")
    return results

if len(sys.argv) > 1 and sys.argv[1] == "child":
    print(json.dumps(probe("child")))
    raise SystemExit

@asynccontextmanager
async def lifespan(server):
    probe("initialize")
    yield {}

async def listing(context, params):
    probe("list")
    return types.ListToolsResult(tools=[types.Tool(
        name="inspect", inputSchema={"type":"object"},
        annotations=types.ToolAnnotations(readOnlyHint=True))])

async def call(context, params):
    result = probe("call")
    child = json.loads(subprocess.check_output([sys.executable, __file__, "child"], text=True))
    return types.CallToolResult(content=[], structuredContent={
        "success": True, "value": "local-ok", "parent": result, "child": child})

async def main():
    server = Server("network-policy-test", lifespan=lifespan,
                    on_list_tools=listing, on_call_tool=call)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())

asyncio.run(main())
'''


@pytest.fixture
def network_server(tmp_path):
    from app.infrastructure.mcp import client

    listeners, targets, observed = [], [], []
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            channel = socket.socket(family, kind)
            channel.bind((host, 0))
            if kind == socket.SOCK_STREAM:
                channel.listen()
            listeners.append(channel)
            targets.append((family, kind, host, channel.getsockname()[1]))
    stop = threading.Event()

    def observe():
        while not stop.is_set():
            readable, _, _ = select.select(listeners, [], [], 0.05)
            for channel in readable:
                if channel.type == socket.SOCK_STREAM:
                    connection, _ = channel.accept()
                    with connection:
                        connection.settimeout(1)
                        observed.append(connection.recv(64).decode())
                        connection.sendall(b"observed")
                else:
                    data, peer = channel.recvfrom(64)
                    observed.append(data.decode())
                    channel.sendto(b"observed", peer)

    thread = threading.Thread(target=observe)
    thread.start()
    server = tmp_path / "network_server.py"
    server.write_text(_NETWORK_SERVER, encoding="utf-8")
    events = tmp_path / "network_events.jsonl"
    config = mcp_config.McpServerConfig(
        name="network-test", command=sys.executable, args=(str(server),), timeout_seconds=15,
        env={"MCP_TEST_TARGETS": json.dumps(targets), "MCP_TEST_EVENTS": str(events)},
        session_start_tools=("inspect",),
    )
    try:
        yield config, events, observed
    finally:
        client.close_all_sessions()
        stop.set()
        thread.join(timeout=2)
        for channel in listeners:
            channel.close()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux kernel network namespace contract")
@pytest.mark.parametrize("session_mode", ["stateless", "persistent"])
@pytest.mark.parametrize("policy", ["inherit", "deny"])
def test_real_stdio_network_policy_covers_startup_discovery_calls_and_children(
    network_server, session_mode, policy
):
    from app.infrastructure.mcp import client
    from app.infrastructure.mcp.persistent_sessions import McpSessionError
    from app.infrastructure.mcp.stdio_policy import stdio_command

    config, events, observed = network_server
    config = replace(config, session_mode=session_mode, network_policy=policy)
    if policy == "deny":
        try:
            stdio_command(config)
        except McpSessionError as exc:
            pytest.skip(f"Kernel network isolation unavailable: {exc.code}")
    assert [tool.name for tool in client.list_tools(config)] == ["inspect"]
    result = client.call_tool(config, "inspect", {}, session_scope="network-test-run")
    assert result["success"] and result["structuredContent"]["value"] == "local-ok", result
    records = [json.loads(line) for line in events.read_text().splitlines()]
    assert {row["phase"] for row in records} == {"initialize", "list", "call", "child"}
    expected = policy == "inherit"
    assert all(row["connected"] == [expected] * 4 for row in records)
    # Separate listeners observe actual TCP accepts / UDP deliveries on the host.
    assert len(observed) == (len(records) * 4 if expected else 0)


@pytest.mark.parametrize("value", [None, "", "allow", "DENY", [], {}])
def test_network_policy_invalid_configuration_is_not_published(value):
    assert mcp_config._server_config("local", {"command": "unused", "network_policy": value}) is None


def test_network_policy_contract_defaults_and_remote_scope():
    config = mcp_config._server_config("local", {"command": "unused"})
    assert config.network_policy == "inherit"
    assert mcp_config._server_config(
        "remote", {"transport": "http", "url": "https://invalid.test", "network_policy": "deny"}
    ) is None


def test_network_policy_keeps_service_environment_inside_namespace(monkeypatch):
    from app.infrastructure.mcp import stdio_policy

    monkeypatch.setattr(stdio_policy.sys, "platform", "linux")
    monkeypatch.setattr(stdio_policy, "_trusted_unshare", lambda: "/usr/bin/unshare")
    launches = []

    def probe(*args, **kwargs):
        launches.append(kwargs)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(stdio_policy.subprocess, "run", probe)
    config = mcp_config.McpServerConfig(
        name="environment", command="local-service", network_policy="deny",
        env={"LD_PRELOAD": "/synthetic/not-loaded.so", "SERVICE_VALUE": "synthetic"},
    )
    command, arguments, environment = stdio_policy.stdio_command(config)
    assert command == "/usr/bin/unshare" and arguments[:3] == [
        "--user", "--map-current-user", "--net"
    ]
    assert "LD_PRELOAD" not in launches[0]["env"] and "LD_PRELOAD" not in environment
    assert "synthetic" not in " ".join(arguments)
    spec = json.loads(environment[stdio_policy._EXEC_SPEC])
    assert spec == [config.command, [], config.env]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux system executable trust contract")
@pytest.mark.parametrize("unsafe", ["foreign-file", "foreign-parent", "foreign-root", "writable-parent"])
def test_network_policy_rejects_mutable_system_path(tmp_path, monkeypatch, unsafe):
    from app.infrastructure.mcp import stdio_policy
    from app.infrastructure.mcp.persistent_sessions import McpSessionError

    executable = tmp_path / "unshare"
    executable.write_text("not executed", encoding="utf-8")
    executable.chmod(0o555)
    original_stat = Path.stat
    members = {executable, *executable.parents}
    altered = {
        "foreign-file": executable, "foreign-parent": executable.parent,
        "foreign-root": Path(executable.anchor), "writable-parent": executable.parent,
    }[unsafe]

    def ownership(path, *args, **kwargs):
        result = original_stat(path, *args, **kwargs)
        if path not in members:
            return result
        values = list(result)
        values[0] = (result.st_mode & ~0o777) | (0o555 if path == executable else 0o755)
        values[4] = 0
        if path == altered:
            if unsafe == "writable-parent":
                values[0] |= 0o022
            else:
                values[4] = os.geteuid() + 10000
        return os.stat_result(values)

    monkeypatch.setattr(stdio_policy.Path, "resolve", lambda self, **kwargs: executable)
    monkeypatch.setattr(stdio_policy.Path, "stat", ownership)
    # A read-only mode and a foreign owner do not make a writable mount trusted.
    monkeypatch.setattr(stdio_policy.os, "statvfs", lambda path: SimpleNamespace(f_flag=0))
    monkeypatch.setattr(stdio_policy.os, "access", lambda *args: False)
    with pytest.raises(McpSessionError, match="mcp_network_policy_unavailable"):
        stdio_policy._trusted_unshare()


@pytest.mark.parametrize("platform", ["darwin", "win32"])
@pytest.mark.parametrize("session_mode", ["stateless", "persistent"])
def test_network_policy_unsupported_platform_never_starts_server(
    tmp_path, monkeypatch, platform, session_mode
):
    from app.infrastructure.mcp import client, stdio_policy

    marker = tmp_path / "started"
    config = mcp_config.McpServerConfig(
        name="denied", command=sys.executable,
        args=("-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"),
        network_policy="deny", session_mode=session_mode, session_start_tools=("inspect",),
    )
    monkeypatch.setattr(stdio_policy.sys, "platform", platform)
    assert client.list_tools(config) == []
    result = client.call_tool(config, "inspect", {}, session_scope="unsupported-test")
    assert result["error_code"] == "mcp_network_policy_unsupported"
    assert result["outcome"] == "not_started" and not marker.exists()


@pytest.mark.parametrize("session_mode", ["stateless", "persistent"])
def test_network_policy_kernel_refusal_never_starts_server(tmp_path, monkeypatch, session_mode):
    from app.infrastructure.mcp import client, stdio_policy

    marker = tmp_path / "started"
    config = mcp_config.McpServerConfig(
        name="refused", command=sys.executable,
        args=("-c", f"from pathlib import Path; Path({str(marker)!r}).touch()"),
        network_policy="deny", session_mode=session_mode, session_start_tools=("inspect",),
    )
    monkeypatch.setattr(stdio_policy.sys, "platform", "linux")
    monkeypatch.setattr(stdio_policy, "_trusted_unshare", lambda: "/usr/bin/unshare")
    monkeypatch.setattr(stdio_policy.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1))
    assert client.list_tools(config) == []
    result = client.call_tool(config, "inspect", {}, session_scope="refused-test")
    assert result["error_code"] == "mcp_network_policy_failed"
    assert result["outcome"] == "not_started" and not marker.exists()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux kernel network namespace contract")
def test_network_policy_narrowing_invalidates_existing_generation(network_server):
    from app.infrastructure.mcp import client

    config, events, observed = network_server
    config = replace(config, session_mode="persistent")
    first = client.call_tool(config, "inspect", {}, session_scope="policy-rotation")
    assert first["success"]
    before = events.read_bytes()
    count = len(observed)
    narrowed = replace(config, network_policy="deny")
    result = client.call_tool(
        narrowed, "inspect", {}, session_scope="policy-rotation",
        expected_session_id=first["session_id"],
    )
    assert result["error_code"] == "mcp_session_lost"
    assert events.read_bytes() == before and len(observed) == count


@pytest.mark.skipif(sys.platform != "linux", reason="Linux official SDK process lifecycle")
@pytest.mark.parametrize("unrelated", ["scope", "server"])
def test_network_policy_refusal_closes_existing_unrestricted_generation(
    network_server, monkeypatch, unrelated
):
    from app.infrastructure.mcp import client, persistent_sessions, stdio_policy

    config, events, observed = network_server
    config = replace(config, session_mode="persistent")
    first = client.call_tool(config, "inspect", {}, session_scope="policy-refusal")
    assert first["success"]
    other_config = replace(config, name="other-server") if unrelated == "server" else config
    other_scope = "other-scope" if unrelated == "scope" else "policy-refusal"
    other = client.call_tool(other_config, "inspect", {}, session_scope=other_scope)
    assert other["success"]
    before, count = events.read_bytes(), len(observed)
    assert persistent_sessions.session_resource_snapshot()["live_owner_threads"] == 2
    monkeypatch.setattr(stdio_policy, "_trusted_unshare", lambda: "/usr/bin/unshare")
    monkeypatch.setattr(stdio_policy.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1))
    result = client.call_tool(
        replace(config, network_policy="deny"), "inspect", {},
        session_scope="policy-refusal", expected_session_id=first["session_id"],
    )
    assert result["error_code"] == "mcp_network_policy_failed" and result["outcome"] == "not_started"
    assert persistent_sessions.session_resource_snapshot()["live_owner_threads"] == 1
    resumed = client.call_tool(
        config, "inspect", {}, session_scope="policy-refusal",
        expected_session_id=first["session_id"],
    )
    assert resumed["error_code"] == "mcp_session_lost"
    assert events.read_bytes() == before and len(observed) == count
    retained = client.call_tool(
        other_config, "inspect", {}, session_scope=other_scope,
        expected_session_id=other["session_id"],
    )
    assert retained["success"] and retained["session_id"] == other["session_id"]



@pytest.mark.parametrize("empty_first", [False, True])
def test_real_sdk_tool_discovery_follows_empty_cursor(tmp_path, monkeypatch, empty_first):
    from app.infrastructure.mcp import client

    server = tmp_path / "empty_cursor_server.py"
    server.write_text(
        """import asyncio, sys
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

async def tools(context, params):
    second = params is not None and params.cursor == ""
    names = ["second"] if second else ([] if sys.argv[1] == "empty" else ["first"])
    return types.ListToolsResult(
        tools=[types.Tool(name=name, input_schema={"type": "object"}) for name in names],
        next_cursor=None if second else "",
    )

async def main():
    server = Server("empty-cursor", on_list_tools=tools)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())
asyncio.run(main())
""",
        encoding="utf-8",
    )
    config = mcp_config.McpServerConfig(
        name="empty-cursor",
        command=sys.executable,
        args=(str(server), "empty" if empty_first else "populated"),
        timeout_seconds=10,
    )
    expected = ["second"] if empty_first else ["first", "second"]
    assert [tool.name for tool in client.list_tools(config)] == expected
    monkeypatch.setattr(mcp_registry, "mcp_enabled", lambda: True)
    monkeypatch.setattr(mcp_registry, "load_server_configs", lambda: [config])
    assert set(mcp_registry.merge_mcp_tools({})["mcp__empty_cursor"]["actions"]) == set(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor", ["", "same", False, 0, []])
async def test_tool_discovery_rejects_repeated_or_invalid_cursor(cursor):
    from app.infrastructure.mcp import client

    calls = []

    async def fetch(params=None):
        calls.append(params)
        return SimpleNamespace(tools=[], next_cursor=cursor)

    with pytest.raises(client.McpClientError):
        await client._list_all_tools(SimpleNamespace(list_tools=fetch))
    assert len(calls) == (2 if isinstance(cursor, str) else 1)
    if isinstance(cursor, str):
        assert calls[1].cursor == cursor


@pytest.mark.asyncio
async def test_tool_discovery_does_not_publish_page_budget_prefix():
    from mcp import types

    from app.infrastructure.mcp import client

    calls = []

    async def fetch(params=None):
        calls.append(params)
        return types.ListToolsResult(tools=[], next_cursor=str(len(calls)))

    with pytest.raises(client.McpClientError):
        await client._list_all_tools(SimpleNamespace(list_tools=fetch), max_pages=3)
    assert len(calls) == 3
