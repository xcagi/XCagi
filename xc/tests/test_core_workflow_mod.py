"""xcagi-core-workflow-employees：Mod（房子）+ 四名员工（家具）静态与路由冒烟。"""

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


def test_manifest_one_mod_four_employees(mod_dir: Path) -> None:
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


def test_blueprints_registers_employee_routes(mod_dir: Path) -> None:
    bp = mod_dir / "backend" / "blueprints.py"
    text = bp.read_text(encoding="utf-8")
    assert "register_fastapi_routes" in text
    for emp in EMPLOYEE_IDS:
        assert emp in text
        assert "emp_run" in text or f"/employees/{emp}" in text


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
        assert read_success(out) is True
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

    @app.get("/api/shipment/list")
    def shipment_list(limit: int, principal=Depends(require_agent_principal)):
        shipment_reads.append((principal.user_id, principal.tenant_id))
        assert limit == 5
        return {"revision": len(shipment_reads)}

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
    assert {item["id"] for item in env.client.get(env.base).json()["data"]} == {
        *EMPLOYEE_IDS,
        "wechat_msg",
    }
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
    for revision in (1, 2):
        receipt = env.client.post(endpoint, headers=env.actor.headers, json=body).json()
        assert receipt["data"]["ok"], receipt
        snippet = receipt["data"]["items"][0]["snippet"]
        assert json.loads(snippet)["revision"] == revision
    assert env.reads == [(str(env.actor.user_id), "7")] * 2
    headers = {**env.actor.headers, "Idempotency-Key": "audit-click"}
    first = env.client.post(endpoint, headers=headers, json=body).json()
    replay = env.client.post(endpoint, headers=headers, json=body).json()
    assert len(env.reads) == 3
    assert first["run_id"] == replay["run_id"] and replay["deduplicated"]
    assert not replay["data"]["warnings"]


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
        assert not client.get(endpoint).json()["success"]  # Unlisted file cannot add an employee.
        manifest_path = root / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["workflow_employees"].append({"id": "wechat_msg", "label": "微信消息处理 AI 员工"})
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert client.get(endpoint).status_code == 401
        first = client.get(endpoint, headers=env.actor.headers).json()
        member.with_suffix(".txt").write_text("two")
        second = client.get(endpoint, headers=env.actor.headers).json()
        assert first["data"]["summary"] == "one" and second["data"]["summary"] == "two"
        assert first["run_id"] != second["run_id"]
        member.unlink()
        assert not client.get(endpoint, headers=env.actor.headers).json()["success"]


def test_deployment_host_observation_never_forwards_implicit_session(workflow_api, monkeypatch):
    import httpx

    env = workflow_api
    monkeypatch.setenv("XCAGI_HOST_BASE_URL", "https://configured.example")
    observed = []

    def shipment(request):
        observed.append(request.url)
        assert not any(
            key in request.headers for key in ("authorization", "cookie", "x-session-id")
        )
        return httpx.Response(200, json={"revision": "external"})

    original_client = httpx.AsyncClient

    def external_client(**kwargs):
        return original_client(transport=httpx.MockTransport(shipment), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", external_client)
    result = env.client.post(
        f"{env.base}/shipment_mgmt/run", headers=env.actor.headers, json={"action": "audit_summary"}
    ).json()
    assert result["success"] and json.loads(result["data"]["items"][0]["snippet"]) == {
        "revision": "external"
    }
    assert observed == [httpx.URL("https://configured.example/api/shipment/list?limit=5")]
    assert not env.reads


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
