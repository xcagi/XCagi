"""xcagi-core-workflow-employees：已安装成员与 HTTP 路由回归。"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

import pytest

from app.http.response_envelope import read_success
from app.mod_sdk.mod_source_paths import mod_source_dir
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

REPO_ROOT = Path(__file__).resolve().parents[1]
MOD_ID = "xcagi-core-workflow-employees"
EMPLOYEE_IDS = ("label_print", "shipment_mgmt", "receipt_confirm")

MOD_DIRS = [
    mod_source_dir(MOD_ID) or (REPO_ROOT / "mods" / MOD_ID),
    REPO_ROOT / "XCAGI" / "mods" / MOD_ID,
]


@pytest.fixture(params=MOD_DIRS, ids=["mods", "XCAGI/mods"])
def mod_dir(request: pytest.FixtureRequest) -> Path:
    p: Path = request.param
    if not p.is_dir():
        pytest.skip(f"missing {p}")
    return p


def test_manifest_current_members(mod_dir: Path) -> None:
    manifest_path = mod_dir / "manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["id"] == MOD_ID
    assert data.get("artifact", "mod") == "mod" or "artifact" not in data
    wf = data.get("workflow_employees") or []
    ids = {e["id"] for e in wf}
    assert ids == set(EMPLOYEE_IDS)
    for e in wf:
        assert e.get("api_base_path", "").startswith("employees/")


def test_employee_modules_exist(mod_dir: Path) -> None:
    for emp in EMPLOYEE_IDS:
        py = mod_dir / "backend" / "employees" / f"{emp}.py"
        assert py.is_file(), py
        text = py.read_text(encoding="utf-8")
        assert "async def run" in text


_EMPLOYEE_ACTIONS = {
    "label_print": ("status", "signal_ack"),
    "shipment_mgmt": ("status", "audit_summary"),
    "receipt_confirm": ("status", "feedback_ack"),
}


@pytest.mark.parametrize("emp", EMPLOYEE_IDS)
def test_employee_run_callable(mod_dir: Path, emp: str) -> None:
    """不启动 HTTP 服务，直接加载员工模块并调用 run。"""
    sys.path.insert(0, str(REPO_ROOT))
    try:
        from app.infrastructure.mods.mod_manager import import_mod_backend_py

        mod = import_mod_backend_py(str(mod_dir), MOD_ID, f"employees/{emp}")
        assert hasattr(mod, "run")
        import asyncio

        out = asyncio.run(mod.run({"action": "status"}, {}))
        assert read_success(out) is True
        assert out.get("meta", {}).get("employee_id") == emp or emp in str(out.get("summary", ""))
    finally:
        if str(REPO_ROOT) in sys.path:
            sys.path.remove(str(REPO_ROOT))


@pytest.mark.parametrize("emp", EMPLOYEE_IDS)
@pytest.mark.parametrize("action", ["status", "extended"])
def test_employee_run_extended_actions(mod_dir: Path, emp: str, action: str) -> None:
    """Phase 2：signal_ack / audit_summary / feedback_ack / enqueue_ack 等 action 可调用。"""
    acts = _EMPLOYEE_ACTIONS[emp]
    if action == "status":
        payload = {"action": "status"}
    else:
        payload = {
            "action": acts[1],
            "line": "test-line",
            "detail": "test-detail",
            "contact": "test-contact",
            "purchaseUnit": "unit-a",
            "headline": "audit-headline",
        }
    sys.path.insert(0, str(REPO_ROOT))
    try:
        from app.infrastructure.mods.mod_manager import import_mod_backend_py

        mod = import_mod_backend_py(str(mod_dir), MOD_ID, f"employees/{emp}")
        import asyncio

        out = asyncio.run(mod.run(payload, {}))
        expect_ok = emp != "shipment_mgmt" or action == "status"
        assert read_success(out) is expect_ok
        assert out.get("meta", {}).get("employee_id") == emp
    finally:
        if str(REPO_ROOT) in sys.path:
            sys.path.remove(str(REPO_ROOT))


@pytest.fixture
def workflow_api(tmp_path, monkeypatch, trusted_actor):
    from types import SimpleNamespace

    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    from app.application.agent_orchestrator import orchestrator, run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.fastapi_routes.domains.shipment.shipment_orders import router as shipment_router
    from app.infrastructure.auth.agent_principal import require_agent_principal
    from app.infrastructure.mods.mod_manager import ModManager, import_mod_backend_py
    from app.mod_sdk import mods_bus

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.delenv("XCAGI_HOST_BASE_URL", raising=False)
    actor = trusted_actor(role="admin")
    repo = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    monkeypatch.setattr(orchestrator, "get_agent_run_repository", lambda: repo)
    monkeypatch.setattr(run_repository, "get_agent_run_repository", lambda: repo)
    root = REPO_ROOT / "mods" / "employees" / MOD_ID
    manager = ModManager(str(root.parent))
    monkeypatch.setattr(mods_bus, "get_mod_manager", lambda: manager)
    app = FastAPI()
    import_mod_backend_py(str(root), MOD_ID, "blueprints").register_fastapi_routes(app, MOD_ID)
    shipment_reads = []

    def observe(principal=Depends(require_agent_principal)):
        shipment_reads.append((principal.user_id, principal.tenant_id))

    app.include_router(shipment_router, dependencies=[Depends(observe)])

    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            actor=actor,
            repo=repo,
            reads=shipment_reads,
            base=f"/api/mod/{MOD_ID}/employees",
        )


def test_member_status_is_pure_and_missing_historical_route_stays_unavailable(
    workflow_api, monkeypatch
):
    from app.mod_sdk import mods_bus

    def unexpected_import(*_args, **_kwargs):
        pytest.fail("reading static status must never import an employee script")

    monkeypatch.setattr(mods_bus, "import_mod_backend_py", unexpected_import)
    env = workflow_api
    roster = env.client.get(env.base).json()["data"]
    status = env.client.get(env.base.removesuffix("/employees") + "/status").json()["data"]
    assert (
        [row["id"] for row in roster]
        == [row["stem"] for row in status["employees"]]
        == list(EMPLOYEE_IDS)
    )
    assert env.client.post(f"{env.base}/unrecognized/run").status_code == 404
    operations = [
        p for p in env.client.get("/openapi.json").json()["paths"] if p.startswith(env.base + "/")
    ]
    assert set(operations) == {f"{env.base}/{{employee_id}}/{op}" for op in ("run", "status")}
    for employee in EMPLOYEE_IDS:
        out = env.client.get(
            f"{env.base}/{employee}/status", params={"_eid": "wechat_msg", "_stem": "wechat_msg"}
        ).json()
        assert out["success"] and out["data"]["meta"]["employee_id"] == employee
    for method, operation in (("get", "status"), ("post", "run")):
        out = getattr(env.client, method)(f"{env.base}/wechat_msg/{operation}").json()
        assert not out["success"] and out["data"]["meta"]["employee_id"] == "wechat_msg"
    assert not env.reads and not env.repo.list_recent()


@pytest.mark.parametrize(
    "employee,action", [("label_print", "signal_ack"), ("receipt_confirm", "feedback_ack")]
)
def test_member_ack_replays_one_original_employee_call(workflow_api, employee, action):
    from app.infrastructure.tenant_scope import tenant_scope

    env = workflow_api
    endpoint = f"{env.base}/{employee}/run?_eid=shipment_mgmt&_stem=shipment_mgmt"
    body = {"action": action, "line": "工单 18", "employee_id": "shipment_mgmt"}
    headers = {**env.actor.headers, "Idempotency-Key": "client-event-18"}
    assert env.client.post(endpoint, json=body).status_code == 401
    first = env.client.post(endpoint, headers=headers, json=body)
    assert first.status_code == 200, first.text
    data = first.json()
    assert data["success"] and data["data"]["meta"]["employee_id"] == employee, data
    replay = env.client.post(endpoint, headers=headers, json=body).json()
    assert (
        replay["deduplicated"]
        and replay["run_id"] == data["run_id"]
        and replay["data"] == data["data"]
    )
    with tenant_scope(7):
        run = env.repo.get(data["run_id"])
    assert [(call.tool_id, call.action) for call in run.tool_calls] == [("employee", "execute")]
    assert run.steps[0].params["employee_id"] == employee
    assert not env.reads
    unsupported = env.client.post(
        endpoint, headers=env.actor.headers, json={"action": "unknown"}
    ).json()
    assert unsupported["success"] and not unsupported["data"]["ok"], unsupported
    assert unsupported["execution_state"] == "failed"


def test_shipment_observation_uses_current_actor_and_explicit_replay(workflow_api, trusted_actor):
    env = workflow_api
    endpoint = f"{env.base}/shipment_mgmt/run"
    body = {"action": "audit_summary", "purchaseUnit": "甲公司"}
    denied = trusted_actor(role="isolated", permissions=[])
    assert env.client.post(endpoint, headers=denied.headers, json=body).status_code == 403
    assert not env.reads
    from app.db.models import ShipmentRecord
    from app.infrastructure.tenant_scope import tenant_scope

    def ship(tenant, unit):
        with tenant_scope(tenant), env.actor.factory.begin() as db:
            row = ShipmentRecord(
                purchase_unit=unit, product_name="样件", quantity_kg=2, quantity_tins=1
            )
            db.add(row)
            db.flush()
            return row.id

    ship(9, "甲公司")
    ship(7, "乙公司")
    ids = []
    for _ in range(2):
        ids.append(ship(7, "甲公司"))
        receipt = env.client.post(endpoint, headers=env.actor.headers, json=body).json()
        assert receipt["data"]["ok"], receipt
        assert {r["id"] for r in receipt["data"]["items"]} == set(ids)
        assert all(r["purchase_unit"] == "甲公司" for r in receipt["data"]["items"])
    assert env.reads == [(str(env.actor.user_id), "7")] * 2
    headers = {**env.actor.headers, "Idempotency-Key": "audit-click"}
    first = env.client.post(endpoint, headers=headers, json=body).json()
    replay = env.client.post(endpoint, headers=headers, json=body).json()
    assert len(env.reads) == 3
    assert first["run_id"] == replay["run_id"] and replay["deduplicated"]
    assert not replay["data"]["warnings"] and replay["data"] == first["data"]
    missing = env.client.post(
        endpoint,
        headers=env.actor.headers,
        json={**body, "purchaseUnit": "无出货", "headline": "已签收"},
    ).json()
    assert missing["execution_state"] == "failed"
    assert not missing["data"]["ok"] and not missing["data"]["items"]


def test_bounded_shipment_read_keeps_existing_provider_contract(workflow_api, monkeypatch):
    from app.mod_sdk import erp_domain_dispatch

    env = workflow_api
    rows = [{"id": i} for i in range(1, 8)]

    def provider(domain, action, *, unit, unit_name):
        assert (domain, action, unit, unit_name) == ("shipment", "records_list", "甲", None)
        return {"success": True, "data": rows, "source": "installed"}

    monkeypatch.setattr(erp_domain_dispatch, "try_invoke_erp_domain_handler", provider)
    endpoint = "/api/shipment/shipment-records/records"
    for params, expected in [({"unit": "甲"}, rows), ({"unit": "甲", "per_page": 5}, rows[:5])]:
        out = env.client.get(endpoint, headers=env.actor.headers, params=params)
        assert out.json() == {"success": True, "data": expected, "source": "installed"}


def test_preexisting_installed_member_status_reads_its_current_file(
    workflow_api, monkeypatch, tmp_path
):
    import shutil

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.infrastructure.mods.mod_manager import ModManager, import_mod_backend_py
    from app.mod_sdk import mods_bus

    env = workflow_api
    root = tmp_path / "installed" / MOD_ID
    shutil.copytree(REPO_ROOT / "mods" / "employees" / MOD_ID, root)
    member = root / "backend" / "employees" / "wechat_msg.py"
    member.write_text(
        "from pathlib import Path\ndef run(payload, ctx):\n"
        "    return {'ok': True, 'summary': Path(__file__).with_suffix('.txt').read_text(), "
        "'items': [], 'warnings': [], 'error': '', 'meta': {'employee_id': ctx['employee_id']}}\n"
    )
    member.with_suffix(".txt").write_text("one")
    manager = ModManager(str(root.parent))
    monkeypatch.setattr(mods_bus, "get_mod_manager", lambda: manager)
    app = FastAPI()
    import_mod_backend_py(str(root), MOD_ID, "blueprints").register_fastapi_routes(app, MOD_ID)
    endpoint = f"{env.base}/wechat_msg/status"
    with TestClient(app) as client:

        def listed():
            return [e["id"] for e in client.get(env.base).json()["data"]]

        assert "wechat_msg" not in listed()
        assert not client.get(endpoint).json()["success"]  # Unlisted file cannot add an employee.
        manifest_path = root / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["workflow_employees"].append({"id": "wechat_msg", "label": "微信消息处理 AI 员工"})
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert listed().count("wechat_msg") == 1
        assert client.get(endpoint).status_code == 401
        first = client.get(endpoint, headers=env.actor.headers).json()
        member.with_suffix(".txt").write_text("two")
        second = client.get(endpoint, headers=env.actor.headers).json()
        assert first["data"]["summary"] == "one" and second["data"]["summary"] == "two"
        assert first["run_id"] != second["run_id"]
        member.unlink()
        assert "wechat_msg" not in listed()
        assert not client.get(endpoint, headers=env.actor.headers).json()["success"]


def test_deployment_host_cannot_supply_the_shipment_receipt(workflow_api, monkeypatch):
    import httpx

    env = workflow_api
    monkeypatch.setenv("XCAGI_HOST_BASE_URL", "https://configured.example")
    external_calls = []

    def external(request):
        external_calls.append(request.url)
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [{"id": 17, "purchase_unit": "甲公司", "tenant_id": 7, "status": "signed"}],
            },
        )

    original_client = httpx.AsyncClient

    def client(**kwargs):
        kwargs.setdefault("transport", httpx.MockTransport(external))
        return original_client(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    result = env.client.post(
        f"{env.base}/shipment_mgmt/run", headers=env.actor.headers, json={"action": "audit_summary"}
    ).json()
    assert result["execution_state"] == "failed" and not result["data"]["items"]
    assert not external_calls
    assert env.reads == [(str(env.actor.user_id), "7")]


def test_member_execution_error_keeps_receipt_and_logs_private(workflow_api, monkeypatch, caplog):
    from app.infrastructure.tenant_scope import tenant_scope
    from app.mod_sdk import mods_bus

    env = workflow_api
    root = REPO_ROOT / "mods" / "employees" / MOD_ID
    member = mods_bus.import_mod_backend_py(str(root), MOD_ID, "employees/label_print")
    diagnostic = "private-local-employee-diagnostic"

    async def fail_member(*_args, **_kwargs):
        raise RuntimeError(diagnostic)

    monkeypatch.setattr(member, "run", fail_member)
    caplog.set_level(logging.ERROR)
    response = env.client.post(
        f"{env.base}/label_print/run",
        headers=env.actor.headers,
        json={"action": "signal_ack", "line": "fixture"},
    )
    assert response.status_code == 200
    receipt = response.json()
    assert receipt["execution_state"] == "failed"
    with tenant_scope(7):
        run = env.repo.get(receipt["run_id"])
    assert len(run.tool_calls) == 1
    assert diagnostic not in json.dumps(receipt) and diagnostic not in json.dumps(run.to_dict())
    errors = [
        record for record in caplog.records if record.getMessage() == "workflow employee run failed"
    ]
    assert len(errors) == 1 and errors[0].levelno == logging.ERROR
    assert diagnostic not in caplog.text
