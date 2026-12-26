import json
from pathlib import Path

import pytest
from fastapi import FastAPI

from app.application.capability_catalog import authorized_tool_specs
from app.application.tools.mod_tool_registry import discover_mod_tool_declarations
from app.application.tools.registered_capabilities import execute_registered_capability
from app.db.models import Permission, Role, User
from app.db.models.tenant import Tenant
from app.db.models.user import Session
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.infrastructure.auth.agent_mod_scope import bind_agent_actor_scope
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.registry import ModRegistry


@pytest.fixture
def host(mod_accounts, signed_runtime_mod, tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_OWNED_SOURCE_PROFILE", "guarded-host-v1")
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "data"))
    monkeypatch.setenv("DATABASE_URL", str(mod_accounts.engine.url))
    from cryptography.hazmat.primitives import serialization

    from app.infrastructure.mods.trusted_keys import load_trusted_public_keys

    pem = tmp_path / "trusted.pem"
    pem.write_bytes(
        load_trusted_public_keys()[0].public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    monkeypatch.setenv("XCAGI_MOD_PUBLIC_KEY", str(pem))
    monkeypatch.setenv("XCAGI_MODS_ROOT", str(signed_runtime_mod.root))
    manager = mod_manager.ModManager(str(signed_runtime_mod.root))
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(ModRegistry, "_instance", ModRegistry())
    app = FastAPI()
    from app.infrastructure.mods.mod_auth import ModContextMiddleware

    app.add_middleware(ModContextMiddleware)
    ctx = {
        "user_id": "1",
        "tenant_id": "1",
        "_actor_authorization": bind_agent_actor_scope(session_id="mod-session-1", user_id="1"),
    }
    with request_entitlement_scope():
        try:
            yield manager, app, ctx
        finally:
            for mod in reversed(manager.list_loaded_mods()):
                manager.unload_mod(mod.id)


def run(ctx, tid, action, params):
    result = json.loads(
        execute_registered_capability(
            {"tool_id": tid, "action": action, "params": params}, runtime_context=ctx
        )
    )
    assert result["success"] and result["run_status"] == "completed", (tid, action, result)
    print("RECEIPT", tid, action, result["run_id"], result["run_status"])
    return result["result"]


def test_business_modules(host, mod_accounts, signed_runtime_mod):
    manager, app, _ = host
    root = Path(__file__).resolve().parents[2] / "mods"
    sources = sorted((root / "system").glob("*/manifest.json")) + [
        root / "tools/xcagi-long-recorder/manifest.json"
    ]
    ids = [p.parent.name for p in sources]
    with mod_accounts.sessions.begin() as db:
        db.get(Tenant, 1).owner_user_id = 1
        rights = "customer.view tool.reports.sales_summary tool.sales.query tool.finance.ledger_query shipment.view mes.view qms.view project.view scm.plan.view tool.purchase.create_order tool.purchase.query_orders"
        role = Role(name="tester", permissions=[Permission(name=c, code=c) for c in rights.split()])
        db.add(role)
        db.get(User, 1).role = role.name
        db.query(Session).filter_by(user_id=1).one().entitled_mod_ids_json = json.dumps(ids)
    ctx = {
        "user_id": "1",
        "tenant_id": "1",
        "_actor_authorization": bind_agent_actor_scope(session_id="mod-session-1", user_id="1"),
    }
    with request_entitlement_scope():
        set_session_entitlements(
            market_user_id=101, market_username="SUNBIRD", entitled_client_mod_ids=set(ids)
        )
        assert manager.load_mod("xcagi-erp-domain-bridge")
        for file, mid in zip(sources, ids):
            package, _, _ = signed_runtime_mod.build_package(
                mod_id=mid, source=file.parent.resolve()
            )
            ok, msg, _ = manager.install_mod_package(package, owner_scope="tenant:1")
            assert ok, msg
            assert mod_manager._register_single_mod_http_routes(app, manager, mid)
        specs = authorized_tool_specs(ctx)
        tools = discover_mod_tool_declarations()
        assert {tid[5:] for tid in tools} == set(ids)
        assert sum(len(tool["actions"]) for tool in tools.values()) >= 33
        for tid, tool in tools.items():
            receipt = signed_runtime_mod.root / ".install-receipts" / tid[5:] / "receipt.json"
            before = receipt.read_bytes()
            for action in tool["actions"]:
                assert specs[tid, action].read_only
                params = (
                    {"start_date": "2026-01-01", "end_date": "2026-01-31"}
                    if tid == "mod__xcagi-bi"
                    else {}
                )
                run(ctx, tid, action, params)
            assert receipt.read_bytes() == before


def test_new_signed_mod(host, signed_runtime_mod, monkeypatch):
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec
    from app.application.tools.mod_tool_registry import merge_mod_tools, mod_capability_cards

    manager, app, ctx = host
    mid = "sample-erp-mod"
    tid = "mod__" + mid
    set_session_entitlements(
        market_user_id=101,
        market_username="SUNBIRD",
        entitled_client_mod_ids={mid, "taiyangniao-pro"},
    )
    _, source, manifest = signed_runtime_mod.build_package(mod_id=mid)
    query = {"method": "GET", "risk": "low", "read_only": True, "path": "items"}
    actions = {
        "query_items": query,
        "query_write": dict(query, method="POST"),
        "query_invalid": dict(query, risk="unknown"),
        "query_dup": dict(query, path="dup"),
        "query_again": dict(query, path="dup"),
    }
    manifest.update(
        backend={"entry": "blueprints", "init": "mod_init"},
        ai_tools={tid: {"actions": actions}, "products": {"actions": actions}},
    )
    (source / "manifest.json").write_text(json.dumps(manifest))
    (source / "backend").mkdir()
    (source / "backend/blueprints.py").write_text("""
def mod_init():
    pass
def register_fastapi_routes(app,mod_id):
    @app.get("/api/mod/sample-erp-mod/dup")
    @app.get("/api/mod/sample-erp-mod/items")
    def items(limit:int):
        return {"count":limit}
""")
    package, _, _ = signed_runtime_mod.build_package(mod_id=mid, source=source)
    assert not get_tool_action_spec(tid, "query_items")
    ok, msg, _ = manager.install_mod_package(package, owner_scope="tenant:1")
    assert ok, msg
    assert not get_tool_action_spec(tid, "query_items")
    assert mod_manager._register_single_mod_http_routes(app, manager, mid)
    assert merge_mod_tools({"products": {}})["products"] == {}
    assert set(discover_mod_tool_declarations()[tid]["actions"]) == {"query_items"}
    assert mod_capability_cards(mid, ctx)["tools"][0]["actions"][0]["action"] == "query_items"
    assert not mod_capability_cards(mid, dict(ctx, employee_tool_allowlist=[]))["tools"]
    assert run(ctx, tid, "query_items", {"limit": 7})["data"] == {"count": 7}
    monkeypatch.setenv("XCAGI_DISABLE_MODS", "1")
    assert not get_tool_action_spec(tid, "query_items")
    monkeypatch.delenv("XCAGI_DISABLE_MODS")
    assert manager.unload_mod(mid)
    assert not get_tool_action_spec(tid, "query_items")
    manifest["version"] = "1.1.0"
    manifest["ai_tools"][tid]["actions"] = {"query_inventory": query}
    (source / "manifest.json").write_text(json.dumps(manifest))
    updated, _, _ = signed_runtime_mod.build_package(mod_id=mid, source=source)
    ok, msg, _ = manager.install_mod_package(updated, owner_scope="tenant:1")
    assert ok, msg
    assert mod_manager._register_single_mod_http_routes(app, manager, mid)
    assert not get_tool_action_spec(tid, "query_items")
    assert run(ctx, tid, "query_inventory", {"limit": 9})["data"] == {"count": 9}
    assert manager.uninstall_mod(mid)[0]
    assert not mod_capability_cards(mid, ctx)["tools"]
