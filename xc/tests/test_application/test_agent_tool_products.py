"""Two disposable enterprises. No external communication, signing identity or model."""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import zipfile
from contextlib import contextmanager
from time import perf_counter_ns

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.application import agent_tool_lifecycle as tools
from app.application.agent_tool_products import build_candidate
from app.application.tools.mod_tool_registry import (
    discover_mod_tool_declarations,
    execute_mod_action,
)
from app.db.models.user import Session
from app.enterprise.mod_entitlements import request_entitlement_scope, set_session_entitlements
from app.fastapi_routes import agent_tool_lifecycle as routes
from app.fastapi_routes import mod_store_routes, mods_routes
from app.fastapi_routes.domains.agent.route_support import request_runtime_context
from app.infrastructure.auth.tenant_context import resolve_tenant_id
from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.install_receipts import read_verified_install
from app.infrastructure.mods.package_signing import verify_signed_package_bytes
from app.infrastructure.mods.registry import ModRegistry
from app.infrastructure.tenant_scope import tenant_scope
from tests.fixtures.backend_ci_isolation import trusted_actors_on_engine


@contextmanager
def enterprise(path, monkeypatch):
    path.mkdir()
    engine = create_engine(
        f"sqlite:///{path}/host.sqlite",
        poolclass=NullPool,
        connect_args={"check_same_thread": False},
    )
    with monkeypatch.context() as m, request_entitlement_scope():
        m.setenv("AUDIT_LOG_PATH", str(path / "audit.jsonl"))
        m.setenv("WORKSPACE_ROOT", str(path))
        m.setenv("XCAGI_DATA_DIR", str(path))
        tools.reset_for_tests(str(path / "registry.sqlite"))
        try:
            with contextmanager(trusted_actors_on_engine)(engine, m) as create:
                yield create, m
        finally:
            tools.reset_for_tests()


def _produce(create, keyfile, out):
    admin = create(tenant_id=71, role="admin")
    worker = create(tenant_id=71)
    principal = str(worker.user_id)
    api = FastAPI()

    @api.middleware("http")
    async def bind(request, call_next):
        request.state.tenant_id = resolve_tenant_id(request)
        with tenant_scope(request.state.tenant_id):
            return await call_next(request)

    api.include_router(routes.router)
    client = TestClient(api)

    def call(path, body=None, actor=admin, code=200):
        r = client.request(
            "GET" if body is None else "POST",
            "/api/agent-tools" + path,
            headers=actor.headers,
            json=body,
        )
        assert r.status_code == code, r.text
        return r.json().get("data")

    call("/employees", {"principal_id": principal, "role": "employee"}, code=201)
    private = "SyntheticOrchard"
    fields = ["cartons", "width", "loss"]
    inputs = {k: {"type": "integer"} for k in fields}
    inputs["account"] = {"type": "string", "default": private}
    tool = call(
        "",
        {
            "tool_key": "fruit_boxes",
            "name": private,
            "description": "模拟企业内部业务口径",
            "input_schema": {
                "type": "object",
                "properties": inputs,
                "required": fields,
                "additionalProperties": False,
            },
        },
        code=201,
    )
    path = "/" + tool["id"]
    grant = call(path + "/publish", {"scope": "employee", "employee_id": principal})["grant_id"]
    version = tool["current_version_id"]
    steps = [["add", "loss", "width"], ["mul", "cartons", "width"], ["sub", "@1", "loss"]]

    def new(i):
        return {"arguments": dict(zip(fields, [i, i + 3, i - 1], strict=True))}

    source = call(path + "/trial", {**new(2), "steps": steps, "version_id": version}, worker)
    proof = call(path + "/trial/" + source["call_id"])
    call(
        path + "/reviewed-composition/approve",
        {
            "source_call_id": source["call_id"],
            "steps": steps,
            "version_id": version,
            "receipt_sha256": proof["receipt_sha256"],
            "expected": 9,
        },
    )
    candidates = "/product-candidates"
    call(candidates, actor=worker, code=403)
    for i in (2, 3, 3, 3, 4):
        assert call("/reuse", new(i), worker)["output"] == i * (i + 3) - i + 1
    assert not call(candidates)
    call("/reuse", new(5), worker)
    (item,) = call(candidates)
    assert item["distinct_replays"] == 3 and len(item["contract"]["steps"]) == 2
    assert item["price"] is None and not item["listing"]
    print("REVIEW", json.dumps(item, ensure_ascii=False))
    prepare = path + "/product-candidates/prepare"
    req = {"review_sha256": item["review_sha256"], "version": "1.0.0"}
    reviewer = routes.actor_from_request
    with tenant_scope(71):
        actor = reviewer(admin.request)

    def build():
        return build_candidate(actor, tool["id"], req, out_dir=out, private_key=keyfile)[0]

    with pytest.raises(tools.ToolLifecycleError):
        build()
    call(prepare, req, worker, 403)
    call(prepare, {**req, "review_sha256": "old"}, code=409)
    call(prepare, {**req, "version": "latest"}, code=400)
    packages = []
    for tag in ("1.0.0", "1.0.1"):
        req["version"] = tag
        manifest = call(prepare, req)
        assert manifest == {**item["proposal"], "version": tag}
        package = build()
        assert verify_signed_package_bytes(package.read_bytes())["manifest"] == manifest
        with zipfile.ZipFile(package) as archive:
            assert set(archive.namelist()) == {
                "manifest.json",
                "backend/blueprints.py",
                "META-INF/signature.json",
            }
            for forbidden in (
                private,
                *fields,
                "fruit_boxes",
                version,
                grant,
                tool["id"],
                source["call_id"],
                proof["receipt_sha256"],
            ):
                assert all(forbidden.encode() not in archive.read(k) for k in archive.namelist())
        packages.append(package)
    # An additional real execution invalidates the prior review snapshot.
    call("/reuse", new(6), worker)
    with pytest.raises(tools.ToolLifecycleError) as stale:
        build()
    assert stale.value.code == "stale_review"
    call("/permissions/" + grant + "/revoke", {})
    assert not call(candidates)
    with pytest.raises(tools.ToolLifecycleError):
        build()
    return packages, item["module_id"]


def test_signed_portable_product(tmp_path, monkeypatch):
    key = Ed25519PrivateKey.generate()
    secret = tmp_path / "ephemeral.pem"
    secret.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    public = tmp_path / "test-public.pem"
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    monkeypatch.setenv("XCAGI_MOD_PUBLIC_KEY", str(public))
    try:
        with enterprise(tmp_path / "one", monkeypatch) as (creator, _):
            packages, mid = _produce(creator, secret, tmp_path / "packages")
    finally:
        secret.unlink(missing_ok=True)
    with enterprise(tmp_path / "two", monkeypatch) as (creator, m):
        _consume(creator, m, tmp_path / "two", packages, mid, public)


def _consume(create, m, path, packages, mid, public):
    assert not (path / "registry.sqlite").exists()
    root = path / "mods"
    root.mkdir()
    manager = mod_manager.ModManager(str(root))
    m.setattr(mod_manager, "get_mod_manager", lambda: manager)
    m.setattr(ModRegistry, "_instance", ModRegistry())
    m.setattr(mods_routes, "router", None)
    app = FastAPI()
    from app.fastapi_app import factory

    m.setattr(factory, "_app_singleton", app)
    app.include_router(mods_routes.get_mods_router())
    app.include_router(mod_store_routes.router, prefix="/api/mod-store")
    client = TestClient(app)

    def grant(actor, allowed):
        with actor.factory.begin() as db:
            row = db.get(Session, actor.session_row_id)
            row.market_user_id = actor.user_id
            row.market_is_enterprise = True
            row.account_kind = "enterprise"
            row.tenant_id = actor.tenant_id
            row.user.market_user_id = actor.user_id
            row.entitled_mod_ids_json = json.dumps([mid] if allowed else [])

    owner = create(tenant_id=82, mod_id=mid)
    guest = create(tenant_id=83, mod_id=mid)
    grant(owner, True)
    grant(guest, True)
    set_session_entitlements(
        market_user_id=owner.user_id, market_username="demo", entitled_client_mod_ids={mid}
    )

    def upload(pkg):
        r = client.post(
            "/api/mod-store/upload",
            headers=owner.headers,
            params={"activate": "true"},
            files={"file": (pkg.name, pkg.read_bytes(), "application/zip")},
        )
        assert r.status_code == 200 and r.json()["success"], r.text
        receipt = read_verified_install(mid, mods_root=str(root))
        assert receipt["owner_scope"] == "tenant:82"
        assert receipt["package_sha256"] == hashlib.sha256(pkg.read_bytes()).hexdigest()
        print(
            "INSTALL", receipt["package_version"], receipt["package_sha256"], receipt["owner_scope"]
        )
        if not receipt["requires_restart"]:
            assert "mod__" + mid in discover_mod_tool_declarations(mid)
        return receipt

    from app.infrastructure.mods.manifest import ModMetadata, validate_dependencies
    from app.mod_sdk import reviewed_calculation

    parsed = ModMetadata.from_dict(
        verify_signed_package_bytes(packages[0].read_bytes())["manifest"]
    )
    with m.context() as mismatch:
        mismatch.setattr(reviewed_calculation, "API_VERSION", 2)
        assert not validate_dependencies(parsed, [])
    upload(packages[0])
    tool_id = "mod__" + mid
    endpoint = f"/api/mod/{mid}/calculate"

    def use(actor, i, version):
        actions = discover_mod_tool_declarations(mid)[tool_id]["actions"]
        (action,) = actions
        spec = actions[action]
        assert spec["version"] == version and spec["read_only"]
        args = {"value_1": i, "value_2": 7, "value_3": 4}
        from app.application.agent_orchestrator.result_verification import _accepted_report_valid
        from tests.test_application.test_xiaox_tools import _action_args, _execute, _make_bridge

        actor.context = request_runtime_context(actor.request)
        setup = _make_bridge(
            lambda **kwargs: actor,
            m,
            path,
            kind="read",
            customer_names=(),
            message="用已安装的数值计算模块复核本轮数据",
            direct=True,
        )
        catalog = setup.bridge.invoke(
            setup.grant.mcp_token, "capability_search", {"query": "只读数值计算", "limit": 1}
        )
        (offered,) = catalog["capabilities"]
        assert (offered["tool_id"], offered["action"]) == (tool_id, action), offered
        start = perf_counter_ns()
        receipt = _execute(
            setup, _action_args(offered["tool_id"], offered["action"], args, call_id="calculation")
        )
        elapsed = perf_counter_ns() - start
        child = setup.store.repository.get(receipt["run_id"])
        assert receipt["verified"] and child.status == "completed", (
            child.error,
            receipt.get("status"),
        )
        (call,) = child.tool_calls
        (step,) = child.steps
        assert call.params == args and _accepted_report_valid(child, step, call)
        result = call.output
        installed = read_verified_install(mid, mods_root=str(root))
        assert result.get("success") and result["data"] == {
            "output": i * 7 - 4,
            "version": version,
            "package_sha256": installed["package_sha256"],
        }, result
        assert call.metadata["verification"]["status"] == "verified"
        from app.mod_sdk.reviewed_calculation import verify_calculation

        context = child.metadata["runtime_context"]
        fake = {**result, "data": {**result["data"], "output": 0}}
        assert verify_calculation(step, call, fake, context)["code"] == "result_readback_mismatch"
        old = {**result, "data": {**result["data"], "package_sha256": "0" * 64}}
        assert verify_calculation(step, call, old, context)["code"] == "result_readback_mismatch"
        print(
            "USE",
            json.dumps(
                {
                    "found": offered["tool_id"],
                    "version": version,
                    "input": args,
                    "output": result["data"]["output"],
                    "verified": receipt["verified"],
                    "sha256": installed["package_sha256"],
                    "ns": elapsed,
                    "child": child.run_id,
                    "call": call.call_id,
                }
            ),
        )
        return args

    args = use(owner, 11, "1.0.0")
    again = create(tenant_id=82, user_id=owner.user_id, mod_id=mid)
    grant(again, True)
    use(again, 13, "1.0.0")
    assert client.get(endpoint, params=args, headers=guest.headers).status_code == 403
    prior = request_runtime_context(owner.request)
    assert (
        client.get(endpoint, params={**args, "extra": 1}, headers=owner.headers).status_code == 422
    )
    grant(owner, False)
    assert client.get(endpoint, params=args, headers=owner.headers).status_code == 403
    with pytest.raises(HTTPException) as rejected:
        request_runtime_context(owner.request)
    assert rejected.value.status_code == 403
    assert not asyncio.run(execute_mod_action(tool_id, "query_calculation", args, prior))["success"]
    print("REVOKED", rejected.value.status_code)
    grant(owner, True)

    def restart():
        assert manager.unload_mod(mid)
        subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from app.infrastructure.mods.install_receipts import activate_pending_install; sys.exit(0 if activate_pending_install(sys.argv[1],mods_root=sys.argv[2]) else 1)",
                mid,
                str(root),
            ],
            env={**os.environ, "XCAGI_MOD_PUBLIC_KEY": str(public)},
            check=True,
            timeout=60,
        )
        assert mod_manager.ensure_mod_api_ready(mid, owner.session_id)

    assert upload(packages[1])["requires_restart"]
    restart()
    use(owner, 15, "1.0.1")
    rollback = client.post(
        f"/api/mods/{mid}/rollback",
        params={"from_version": "1.0.1", "to_version": "1.0.0"},
        headers=owner.headers,
    )
    assert rollback.status_code == 200 and rollback.json()["data"]["requires_restart"], (
        rollback.text
    )
    restart()
    use(owner, 16, "1.0.0")
    removed = client.post("/api/mod-store/uninstall", json={"mod_id": mid}, headers=owner.headers)
    assert removed.status_code == 200 and removed.json()["success"], removed.text
    assert client.get(endpoint, params=args, headers=owner.headers).status_code == 404
    assert not discover_mod_tool_declarations(mid)
    print("REMOVED", mid)
    assert not (path / "registry.sqlite").exists()
