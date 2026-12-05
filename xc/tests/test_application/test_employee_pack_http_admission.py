from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def entry(tmp_path, monkeypatch, trusted_actor):
    from app.application.agent_orchestrator import orchestrator, run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.infrastructure.mods.mod_manager import import_mod_backend_py

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    actor = trusted_actor(role="admin")
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    monkeypatch.setattr(orchestrator, "get_agent_run_repository", lambda: repository)
    monkeypatch.setattr(run_repository, "get_agent_run_repository", lambda: repository)
    app = FastAPI()
    for pack in ("csv-generate-employee", "csv-full-read-employee"):
        root = Path(__file__).resolve().parents[2] / "mods" / "_employees" / pack
        module = import_mod_backend_py(str(root), pack, "blueprints")
        module.register_fastapi_routes(app, pack)
    return SimpleNamespace(
        client=TestClient(app),
        actor=actor,
        repo=repository,
        root=tmp_path,
        write="/api/mod/csv-generate-employee/employees/csv-generate-employee/run",
        read="/api/mod/csv-full-read-employee/employees/csv-full-read-employee/run",
    )


def test_pack_route_checks_session_before_dispatch(entry):
    assert entry.client.post(entry.write, json={"action": "convert"}).status_code == 401


def test_pack_route_preserves_owned_office_delivery_and_replays_original(entry):
    from app.application.agent_orchestrator.artifact_files import read_verified_run_file
    from app.infrastructure.tenant_scope import tenant_scope

    payload = {"action": "convert", "user_request": "销售额为十二元"}
    response = entry.client.post(entry.write, headers=entry.actor.headers, json=payload)
    assert response.status_code == 200, response.text
    receipt = response.json()
    assert receipt["success"] and receipt["data"]["ok"], receipt
    [artifact] = receipt["artifacts"]
    run_id = receipt["run_id"]
    assert artifact["uri"].startswith(f"/api/agent/runs/{run_id}/artifacts/")
    assert "销售额为十二元" in read_verified_run_file(run_id, artifact).decode("utf-8-sig")
    with tenant_scope(entry.actor.tenant_id):
        run = entry.repo.get(run_id)
        assert len(run.steps) == len(run.tool_calls) == 1
        assert run.tool_calls[0].tool_id == "employee"
    second = entry.client.post(entry.write, headers=entry.actor.headers, json=payload).json()
    assert second["deduplicated"] and second["run_id"] == run_id
    assert second["data"] == receipt["data"] and second["artifacts"] == receipt["artifacts"]


def test_existing_key_conflict_keeps_original_delivery(entry):
    headers = {**entry.actor.headers, "Idempotency-Key": "immutable-output"}
    first = entry.client.post(
        entry.write, headers=headers, json={"action": "convert", "user_request": "first"}
    )
    assert first.status_code == 200 and first.json()["data"]["ok"]
    changed = entry.client.post(
        entry.write, headers=headers, json={"action": "convert", "user_request": "second"}
    )
    assert changed.status_code == 409
    replay = entry.client.post(
        entry.write, headers=headers, json={"action": "convert", "user_request": "first"}
    )
    assert replay.json()["artifacts"] == first.json()["artifacts"]


def test_pack_rejects_missing_permission_and_foreign_file_scope(entry, trusted_actor):
    denied = trusted_actor(role="isolated", permissions=[])
    response = entry.client.post(
        entry.write,
        headers=denied.headers,
        json={"action": "status", "user_id": entry.actor.user_id},
    )
    assert response.status_code == 403 and not response.json()["success"]
    outside = entry.root.parent / "foreign-output.csv"
    response = entry.client.post(
        entry.write,
        headers=entry.actor.headers,
        json={"user_request": "denied", "output_relpath": str(outside)},
    )
    assert response.status_code == 403 and not outside.exists()


def test_reader_status_preserves_original_pack_help_with_no_file(entry):
    response = entry.client.post(entry.read, headers=entry.actor.headers, json={"action": "status"})
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["ok"] and data["meta"]["action"] == "help", data
    assert data["items"][0]["rule_spec"]["default_action"] == "convert"


def test_flat_convert_honors_existing_file_and_requested_output(entry):
    import json

    from app.application.agent_orchestrator.artifact_files import read_verified_run_file
    from app.mod_sdk.owner_workspace import owner_workspace

    pack = "csv-generate-employee"
    workspace = owner_workspace(
        pack, owner_id=f"{entry.actor.tenant_id}/{entry.actor.user_id}"
    ).root
    workspace.mkdir(parents=True)
    (workspace / "原表.json").write_text(
        json.dumps({"columns": ["订单数"], "rows": [{"订单数": 3}]}), encoding="utf-8"
    )
    payload = {
        "file_path": "原表.json",
        "output_relpath": "deliveries/order.csv",
        "action": "convert",
    }
    response = entry.client.post(entry.write, headers=entry.actor.headers, json=payload)
    assert response.status_code == 200, response.text
    receipt = response.json()
    native = receipt["data"]
    assert receipt["success"] and native["ok"], receipt
    assert native["meta"]["action"] == "convert"
    assert native["items"][0]["output_path"] == str(workspace / "deliveries" / "order.csv")
    [artifact] = receipt["artifacts"]
    output = (workspace / "deliveries" / "order.csv").read_bytes()
    assert read_verified_run_file(receipt["run_id"], artifact) == output
    assert "订单数" in output.decode("utf-8-sig")


def test_missing_source_keeps_error_and_cannot_replay_as_success(entry):
    headers = {**entry.actor.headers, "Idempotency-Key": "missing-source"}
    payload = {"action": "convert", "file_path": "unavailable.json"}
    response = entry.client.post(entry.write, headers=headers, json=payload)
    assert response.status_code == 200, response.text
    failed = response.json()
    assert not failed["success"] and not failed["data"]["ok"] and failed["data"]["error"]
    assert not failed.get("artifacts")
    replay = entry.client.post(entry.write, headers=headers, json=payload).json()
    assert replay["run_id"] == failed["run_id"] and replay["deduplicated"]
    assert not replay["success"] and replay["data"] == failed["data"]


def test_control_pack_uses_original_deterministic_auditor(monkeypatch, trusted_actor, tmp_path):
    import json

    from app.application.agent_orchestrator import orchestrator, run_repository
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.infrastructure.mods.mod_manager import import_mod_backend_py

    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    actor = trusted_actor(role="admin", tier="admin", tenant_id=None)
    repository = SQLAlchemyAgentRunRepository(session_factory=actor.factory)
    monkeypatch.setattr(orchestrator, "get_agent_run_repository", lambda: repository)
    monkeypatch.setattr(run_repository, "get_agent_run_repository", lambda: repository)
    name = "llm-ops-engineer"
    root = Path(__file__).resolve().parents[2] / "mods_admin" / "_employees" / name
    config = json.loads((root / "manifest.json").read_text())["employee_config_v2"]["actions"][
        "direct_python"
    ]
    module = import_mod_backend_py(str(root), name, "blueprints")
    app = FastAPI()
    module.register_fastapi_routes(app, name)
    client = TestClient(app)
    url = f"/api/mod/{name}/employees/{name}/run"
    result = client.post(url, headers=actor.headers, json=config["burn_in_fixture"]).json()
    assert result["success"] and result["data"]["ok"], result
    assert result["data"]["read_only"] and result["data"]["health_matrix"]
    assert result["data"]["side_effects"] == []
    assert (
        client.post(url, headers=actor.headers, json=config["burn_in_fixture"]).json()["run_id"]
        == result["run_id"]
    )
    echo_name = "deploy-release-officer"
    echo_root = root.parent / echo_name
    echo_module = import_mod_backend_py(str(echo_root), echo_name, "blueprints")
    echo_module.register_fastapi_routes(app, echo_name)
    echo_payload = {"handler": "echo", "release": "review-only"}
    response = client.post(
        f"/api/mod/{echo_name}/employees/{echo_name}/run", headers=actor.headers, json=echo_payload
    )
    echo = response.json()
    assert echo["success"] and echo["data"]["meta"]["handler"] == "echo", echo
    assert echo["data"]["items"][0]["echo"] == echo_payload


def test_pack_manifests_resolve_one_registered_entry_per_product():
    import ast
    import json

    root = Path(__file__).resolve().parents[2]
    seen = {}
    for directory in ("mods", "mods_admin"):
        for surface in (root / directory / "_employees").glob("*/backend/pack_surface.py"):
            src = surface.read_text()
            if "app.mod_sdk.employee_pack_runtime" not in src:
                continue
            fields = {
                n.targets[0].id: n.value.value
                for n in ast.parse(src).body
                if isinstance(n, ast.Assign)
                and isinstance(n.targets[0], ast.Name)
                and isinstance(n.value, ast.Constant)
            }
            pack = surface.parents[1]
            manifest = json.loads((pack / "manifest.json").read_text())
            assert manifest["id"] == fields["EMPLOYEE_ID"] == pack.name
            assert manifest["id"] not in seen
            seen[manifest["id"]] = directory
            actions = manifest["employee_config_v2"]["actions"]
            assert actions["handlers"]
            assert (actions.get("direct_python") or {}).get("module", fields["STEM"]) == fields[
                "STEM"
            ]
            worker = surface.parent / "employees" / (fields["STEM"] + ".py")
            module = ast.parse(worker.read_text())
            assert any(
                getattr(n, "name", "") == "run"
                or isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "run" for t in n.targets)
                for n in module.body
            )
    assert "csv-generate-employee" in seen and "llm-ops-engineer" in seen
