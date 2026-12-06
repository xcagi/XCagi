"""Office-file parse uses ELT, optional worksheet templates, and approval ingest."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

from app.application.elt.optional_template import (
    choose_optional_template,
    initial_optional_template_index,
)
from app.application.employee_runtime.task_continuity import named_tool_timeout_seconds
from app.application.office_parse_app_service import (
    is_office_elt_chat_message,
    office_chat_elt_reply,
    parse_office_file_elt,
    save_office_file_elt,
)
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def _workbook(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    book = Workbook()
    staff = book.active
    staff.title = "人员"
    staff.append(["产品名称", "数量"])
    staff.append(["甲", 1])
    dept = book.create_sheet("部门")
    dept.append(["产品名称", "数量"])
    dept.append(["乙", 2])
    hidden = book.create_sheet("隐藏")
    hidden.append(["产品名称", "数量"])
    hidden.sheet_state = "hidden"
    book.save(path)
    return path


def test_optional_worksheet_template_matches_capsule_rule():
    templates = [{"id": "人员"}, {"id": "部门"}]
    assert initial_optional_template_index(optional=True) == -1
    assert initial_optional_template_index(optional=False) == 0
    assert choose_optional_template(templates, -1) is None
    assert choose_optional_template(templates, 0)["id"] == "人员"
    assert choose_optional_template(templates, 0, busy=True) is None
    assert choose_optional_template(templates, 5) is None
    assert choose_optional_template(templates, True) is None


def test_recipe_sheet_saves_into_template_library(tmp_path, monkeypatch):
    import contextlib

    from app.application import office_parse_app_service as service

    assert service._elt_target({"target_type": "abnormal"}, ".xlsx") == "knowledge"
    source = tmp_path / "recipe.xlsx"
    source.write_bytes(b"PK-recipe")
    captured: dict[str, object] = {}

    def fake_ingest(**kwargs):
        captured.update(kwargs)
        return {"success": True, "ingested": True, "template": {"id": 1, "name": "生产打印单"}}, 200

    monkeypatch.setattr(
        "app.application.office_template_ingest_app_service.ingest_office_bytes_to_template_library",
        fake_ingest,
    )
    monkeypatch.setattr(
        "app.infrastructure.tenant_scope.tenant_scope",
        lambda _tenant: contextlib.nullcontext(),
    )
    parsed = {
        "detection": {"document_type": "recipe_sheet", "sheet_name": "生产打印单"},
        "file_path": str(source),
        "headers": ["原材料编号", "原料数量（KG)", "工艺流程", "备注"],
    }
    out = service._save_template_candidate(source, parsed, tenant_id=1)
    assert out["pipeline"] == "template"
    assert out["status"] == "ingested"
    assert out["template_name"] == "生产打印单"
    assert captured["source"] == "elt_recipe_template"
    assert [item["label"] for item in captured["field_override"]] == [
        "原材料编号",
        "原料数量（KG)",
        "工艺流程",
        "备注",
    ]


def test_unconfirmed_detection_falls_back_to_knowledge():
    from app.application.office_parse_app_service import _elt_target

    assert _elt_target({"target_type": "abnormal"}, ".xlsx") == "knowledge"
    assert _elt_target({"target_type": "shipment_records"}, ".xlsx") == "shipment_records"


def test_xls_conversion_is_staged_inside_elt_data_root(tmp_path, monkeypatch):
    from app.application import office_parse_app_service as service

    source = tmp_path / "大桶商标.xls"
    source.write_bytes(b"legacy-biff")
    app_data = tmp_path / "appdata"
    monkeypatch.setattr(
        "app.application.reviewed_excel_legacy.ensure_slice_workbook",
        lambda _raw: (b"PK-converted", {}),
    )
    monkeypatch.setattr("app.utils.path_io.path_utils.get_app_data_dir", lambda: app_data)

    converted, cleanup = service._elt_parse_path(source)

    assert cleanup == converted
    assert converted.parent == (app_data / "temp_excel").resolve()
    assert converted.read_bytes() == b"PK-converted"


def test_parse_office_file_goes_through_elt(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    _workbook(tmp_path / "uploads" / "宗南.xlsx")
    seen: dict[str, str] = {}
    from app.application.elt import parsers as parser_mod

    real = parser_mod.parse_file

    def wrapped(path, **kwargs):
        seen["target"] = kwargs.get("target_type")
        return real(path, **kwargs)

    monkeypatch.setattr(parser_mod, "parse_file", wrapped)
    result = parse_office_file_elt("uploads/宗南.xlsx")
    assert seen["target"] == "products"
    assert result["pipeline"] == "elt"
    assert result["selected_template_index"] == -1
    assert [item["label"] for item in result["templates"]] == ["人员", "部门"]


def _patch_save(monkeypatch, tmp_path):
    # Resolve consumers before replacing providers: a first import while patched
    # would retain the fake provider after monkeypatch teardown.
    from app.application.elt import docking_approval

    captured: dict = {}

    class _Owned:
        storage_path = str(tmp_path / "staged.xlsx")
        sha256 = "abc"

    class _Service:
        def save_upload(self, db, **kwargs):
            captured["body"] = kwargs["stream"].read()
            captured["name"] = kwargs["file_name"]
            Path(self_owned.storage_path).write_bytes(captured["body"])
            return {"upload_id": "up-1"}

        def _owned_upload(self, db, upload_id, owner):
            return self_owned

        def create_preview(self, db, **kwargs):
            captured["preview_target"] = kwargs["target_type"]
            return {
                "id": "run-1",
                "status": "preview_ready",
                "preview_revision": "rev-1",
                "target_type": kwargs["target_type"],
                "file_sha256": "abc",
            }

    self_owned = _Owned()

    class _Ingest:
        def knowledge_plan(self, **kwargs):
            return {
                "action": "new",
                "content": "body",
                "source_text": "body",
                "model_applied": False,
            }

    @contextmanager
    def _db():
        yield object()

    monkeypatch.setattr("app.application.elt.service.get_elt_service", lambda: _Service())
    monkeypatch.setattr(
        "app.application.elt.auto_ingest_service.get_auto_ingest_service", lambda: _Ingest()
    )
    monkeypatch.setattr("app.db.session.get_db", _db)
    monkeypatch.setattr("app.request_active_mod_ctx.get_request_active_mod_id", lambda: None)

    def _submit(**kwargs):
        captured["submit"] = kwargs
        return {
            "status": "awaiting_approval",
            "batch_id": "aib-1",
            "approval_request_id": "req-1",
            "success": True,
        }

    monkeypatch.setattr(docking_approval, "submit_docking_write", _submit)
    started = []
    monkeypatch.setattr(
        "app.application.elt.auto_ingest_service.AutoIngestService.start_background",
        lambda *args, **kwargs: started.append(True),
    )
    captured["started"] = started
    return captured


def test_save_queues_docking_approval_and_optional_template(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    _workbook(tmp_path / "uploads" / "宗南.xlsx")
    captured = _patch_save(monkeypatch, tmp_path)
    queued = save_office_file_elt(
        "uploads/宗南.xlsx",
        tenant_id=3,
        owner_user_id=4,
        template_index=-1,
        preview_wait_seconds=0,
        client_disconnected=True,
    )
    assert queued["status"] == "awaiting_approval"
    assert captured["submit"]["template_id"] == ""
    assert captured["submit"]["owned_upload_user_id"] == 4
    assert captured["started"] == []
    assert load_workbook(Path(captured["submit"]["source_path"])).sheetnames == [
        "人员",
        "部门",
        "隐藏",
    ]

    chosen = save_office_file_elt(
        "uploads/宗南.xlsx",
        tenant_id=3,
        owner_user_id=4,
        template_index=0,
        preview_wait_seconds=0,
    )
    assert chosen["template_id"] == "人员"
    assert captured["submit"]["template_id"] == "人员"
    assert captured["submit"]["prepared_plan"]["run_id"] == "run-1"
    assert load_workbook(Path(captured["submit"]["source_path"])).sheetnames == ["人员"]


def test_chat_import_uses_elt_and_does_not_invent_success(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from app.domain.shared_services.tools_workflow_excel_ocr_ops import (
        _registered_router_excel_import,
    )

    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    assert is_office_elt_chat_message("@uploads/宗南.xlsx导入数据库") is True
    missing = office_chat_elt_reply(
        "@uploads/宗南.xlsx导入数据库", {"tenant_id": 1, "local_user_id": 2}
    )
    assert missing["success"] is False
    assert missing["response"].startswith("处理失败：")
    monkeypatch.setattr(
        "app.infrastructure.auth.agent_mod_scope._bound_actor",
        lambda context: SimpleNamespace(id=2, tenant_id=1),
    )
    routed = _registered_router_excel_import(
        "office_stage",
        {},
        {"tenant_id": 1, "local_user_id": 999},
        "",
        "@uploads/宗南.xlsx导入数据库",
    )
    assert routed["success"] is False
    assert routed["response"].startswith("处理失败：")
    denied = _registered_router_excel_import(
        "office_stage", {}, {"tenant_id": 2}, "", "@uploads/宗南.xlsx导入数据库"
    )
    assert denied["success"] is False
    assert "身份" in denied["message"]


def test_office_tool_submits_for_authenticated_owner(monkeypatch):
    from types import SimpleNamespace

    from app.domain.shared_services.tools_workflow_excel_ocr_ops import (
        _registered_router_excel_import,
    )

    submitted = {}
    monkeypatch.setattr(
        "app.infrastructure.auth.agent_mod_scope._bound_actor",
        lambda context: SimpleNamespace(id=2, tenant_id=1),
    )
    monkeypatch.setattr(
        "app.application.office_parse_app_service.parse_office_file_elt",
        lambda path: {"file_name": "a.xlsx", "templates": []},
    )

    def save(path, **kwargs):
        submitted.update(path=path, **kwargs)
        return {
            "file_name": "a.xlsx",
            "status": "awaiting_approval",
            "batch_id": "b1",
            "approval_request_id": "a1",
        }

    monkeypatch.setattr("app.application.office_parse_app_service.save_office_file_elt", save)
    result = _registered_router_excel_import(
        "office_stage", {}, {"tenant_id": 1, "local_user_id": 999}, "", "@uploads/a.xlsx导入数据库"
    )
    assert result["success"] is True
    assert submitted["tenant_id"] == 1 and submitted["owner_user_id"] == 2


@pytest.mark.parametrize("decision", ["approve", "lost_receipt", "reject"])
def test_office_tool_runs_through_agent_after_confirmation(
    trusted_actor, monkeypatch, tmp_path, decision
):
    from copy import deepcopy

    from sqlalchemy import text

    from app.application.agent_orchestrator import AgentOrchestrator
    from app.application.agent_orchestrator.business_harness import (
        BUSINESS_HARNESS_PROTOCOL,
        ensure_terminal_business_result,
    )
    from app.application.agent_orchestrator.result_verification import verify_step_result
    from app.application.agent_orchestrator.run_repository import InMemoryAgentRunRepository
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec
    from app.application.elt.auto_ingest_service import AutoIngestService
    from app.application.elt.docking_approval import verify_office_stage_submission
    from app.application.workflow.workflow_types import PlanGraph, WorkflowNode
    from app.infrastructure.tenant_scope import tenant_scope

    actor = trusted_actor(role="admin")
    spec = get_tool_action_spec("excel_import", "office_stage")
    assert spec is not None and spec.risk == "medium" and not spec.idempotent
    monkeypatch.setattr("app.db.session.SessionLocal", actor.factory)
    monkeypatch.setattr("app.application.customer_app_service.get_customers_session", actor.factory)
    from app.application.agent_orchestrator.tool_process import _caller_business_db_url

    assert _caller_business_db_url() == str(actor.factory.kw["bind"].url)
    message = "@uploads/a.xlsx导入数据库"
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    _workbook(tmp_path / "uploads" / "a.xlsx")
    plan = PlanGraph(
        plan_id="office-stage",
        intent="office_import",
        nodes=[
            WorkflowNode(
                node_id="stage",
                tool_id="excel_import",
                action="office_stage",
                params={},
                risk="medium",
                idempotent=False,
            )
        ],
    )
    context = {**actor.context, "message": message}
    monkeypatch.setattr(
        AutoIngestService,
        "_launch_worker",
        lambda *args: pytest.fail("business ingestion must wait for docking approval"),
    )
    with tenant_scope(actor.tenant_id):
        repository = InMemoryAgentRunRepository()
        orchestrator = AgentOrchestrator(repository=repository)
        waiting = orchestrator.start_run_from_plan(
            user_id=str(actor.user_id), message=message, plan=plan, runtime_context=context
        )
        assert waiting.status == "waiting_user" and not waiting.tool_calls
        with actor.factory() as db:
            assert db.execute(text("SELECT COUNT(*) FROM approval_requests")).scalar_one() == 0
        completed = orchestrator.continue_run(
            waiting.run_id, approved_by=str(actor.user_id), approved_step_id="stage"
        )
    assert completed is not None and completed.status == "completed", (
        completed.error if completed else None,
        [(step.status, step.error, step.output) for step in completed.steps] if completed else None,
    )
    assert "已提交审批" in str(completed.steps[0].output)
    call = completed.tool_calls[0]
    verified = call.metadata["verification"]
    assert verified["status"] == "verified" and verified["accepted"] is True
    evidence = verified["checks"][0]["evidence"]
    assert evidence["submission_verified"] is True
    assert evidence["business_execution_verified"] is False
    business = completed.final_output["business_result"]
    assert business["success"] is False and business["status"] == "pending_approval"
    assert business["pending_approval"] is True
    assert business["evidence"]["approval_request_ids"] == [evidence["approval_request_id"]]
    assert completed.steps[0].output["data"] == {
        "approval_request_id": evidence["approval_request_id"],
        "batch_id": evidence["batch_id"],
        "status": "awaiting_approval",
    }
    read_context = {
        **context,
        "run_id": completed.run_id,
        "step_id": completed.steps[0].step_id,
        "idempotency_key": call.metadata["idempotency_key"],
    }
    # A plausible executor reply cannot substitute another approval, batch or
    # execution identity, even when the tool itself claims success.
    for field, value in (
        ("approval_request_id", "0" * 32),
        ("batch_id", "aib-" + "0" * 16),
        ("status", "applied"),
    ):
        forged = deepcopy(call.output)
        forged["data"][field] = value
        assert (
            verify_office_stage_submission(completed, forged, read_context)["status"] != "verified"
        ), field
    for field in ("user_id", "tenant_id", "run_id", "step_id", "idempotency_key"):
        foreign = {**read_context, field: str(read_context[field]) + "1"}
        assert (
            verify_office_stage_submission(completed, call.output, foreign)["status"] != "verified"
        ), field
    assert (
        verify_office_stage_submission(completed, call.output, read_context)["status"] == "verified"
    )
    restored = repository.get(completed.run_id)
    assert restored is not None
    raw_receipt = deepcopy(restored.tool_calls[0].output)
    with monkeypatch.context() as observing:
        observing.setattr(
            "app.application.elt.docking_approval.submit_docking_write",
            lambda **kwargs: pytest.fail("receipt recovery must not create another approval"),
        )
        assert (
            verify_step_result(
                run=restored,
                step=restored.steps[0],
                call=restored.tool_calls[0],
                context=read_context,
            )["accepted"]
            is True
        )
        restored.final_output["business_result"] = {
            "protocol": BUSINESS_HARNESS_PROTOCOL,
            "status": "completed",
            "success": True,
        }
        recovered = ensure_terminal_business_result(restored)
        assert recovered["status"] == "pending_approval" and recovered["success"] is False
        assert restored.tool_calls[0].output == raw_receipt
    with actor.factory() as db:
        requests = db.execute(
            text("SELECT id, applicant_id, tenant_id, status FROM approval_requests")
        ).all()
        assert len(requests) == 1
        request_id, applicant_id, tenant_id, status = requests[0]
        assert (applicant_id, tenant_id, status) == (actor.user_id, actor.tenant_id, "pending")
    from app.application.approval_workspace_app_service import approve_request, reject_request

    if decision == "reject":
        with tenant_scope(actor.tenant_id):
            rejected = reject_request(
                request_id, actor.request, body={"reason": "Do not import"}, x_user_id=None
            )
            forbidden = approve_request(request_id, actor.request, body={}, x_user_id=None)
        assert rejected["success"] is True
        assert forbidden.status_code == 400
        assert (
            verify_office_stage_submission(completed, call.output, read_context)["status"]
            != "verified"
        )
        with actor.factory() as db:
            assert (
                db.execute(text("SELECT status FROM approval_requests")).scalar_one() == "rejected"
            )
        assert (
            AutoIngestService().get_batch(tenant_id=actor.tenant_id, batch_id=evidence["batch_id"])[
                "status"
            ]
            == "rejected"
        )
        return

    launched = []

    def launch(self, batch):
        launched.append(batch)
        if decision == "lost_receipt":
            raise OSError("synthetic lost launch receipt")

    monkeypatch.setattr(AutoIngestService, "_launch_worker", launch)
    with tenant_scope(actor.tenant_id):
        receipt = approve_request(request_id, actor.request, body={}, x_user_id=None)
    if hasattr(receipt, "body"):
        import json

        receipt = json.loads(receipt.body)
    assert receipt["success"] is False, receipt
    if decision == "lost_receipt":
        assert receipt["data"]["workflow_execution"]["code"] == "outcome_unknown"
    else:
        assert receipt["accepted"] is True
    assert len(launched) == 1 and launched[0]["tenant_id"] == actor.tenant_id
    with actor.factory() as db:
        status, business = db.execute(
            text("SELECT status, business_data FROM approval_requests WHERE id = :id"),
            {"id": request_id},
        ).one()
        assert status == "approved"
        import json

        assert json.loads(business)["workflow_dispatch_claim"]["state"] == "unknown"
    with tenant_scope(actor.tenant_id):
        repeated = approve_request(request_id, actor.request, body={}, x_user_id=None)
    assert repeated.status_code == 400
    assert len(launched) == 1
    assert (
        verify_office_stage_submission(completed, call.output, read_context)["status"] != "verified"
    )


def test_chat_save_picks_named_sheet_like_a_capsule(monkeypatch):
    parsed = {
        "file_path": "uploads/a.xlsx",
        "file_name": "a.xlsx",
        "templates": [
            {"id": "人员", "label": "人员", "sheet": "人员"},
            {"id": "部门", "label": "部门", "sheet": "部门"},
        ],
        "target_type": "products",
        "detection": {"target_type": "products"},
    }
    monkeypatch.setattr(
        "app.application.office_parse_app_service.parse_office_file_elt", lambda path: parsed
    )
    seen: dict = {}

    def _save(path, **kwargs):
        seen.update(kwargs)
        return {
            "file_name": "a.xlsx",
            "status": "awaiting_approval",
            "batch_id": "b1",
            "approval_request_id": "a1",
        }

    monkeypatch.setattr("app.application.office_parse_app_service.save_office_file_elt", _save)
    plain = office_chat_elt_reply("@uploads/a.xlsx导入数据库", {"tenant_id": 3, "user_id": 4})
    assert seen["template_index"] == -1
    assert plain["success"] is True
    assert "数据对接入库" in plain["response"]
    named = office_chat_elt_reply(
        "@uploads/a.xlsx 工作表：部门 导入数据库", {"tenant_id": 3, "user_id": 4}
    )
    assert seen["template_index"] == 1
    assert named["success"] is True
    listed = office_chat_elt_reply("解析办公 @uploads/a.xlsx", {"tenant_id": 3, "user_id": 4})
    assert "可选工作表模板" in listed["response"]
    assert seen["template_index"] == 1


@pytest.mark.parametrize("label", ["没有此表", "隐藏"])
def test_chat_unknown_sheet_never_stages_entire_workbook(tmp_path, monkeypatch, label):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    _workbook(tmp_path / "uploads" / "sheet.xlsx")
    captured = _patch_save(monkeypatch, tmp_path)
    actor = {"tenant_id": 3, "user_id": 4}
    refused = office_chat_elt_reply(f"@uploads/sheet.xlsx 工作表：{label} 导入数据库", actor)
    assert refused["success"] is False and label in refused["response"]
    assert "body" not in captured and "submit" not in captured
    approved = office_chat_elt_reply("@uploads/sheet.xlsx 工作表：部门 导入数据库", actor)
    assert approved["success"] and captured["submit"]["template_id"] == "部门"
    with Path(captured["submit"]["source_path"]).open("rb") as handle:
        assert load_workbook(handle).sheetnames == ["部门"]
    plain = office_chat_elt_reply("@uploads/sheet.xlsx导入数据库", actor)
    assert plain["success"] and captured["submit"]["template_id"] == ""


@pytest.mark.parametrize("change", ["rename", "hide", "reorder"])
def test_stale_worksheet_selection_does_not_stage_file(tmp_path, monkeypatch, change):
    from app.application.elt.errors import EltError

    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    relative = "uploads/a.xlsx"
    path = _workbook(tmp_path / relative)
    parsed = parse_office_file_elt(relative)
    captured = _patch_save(monkeypatch, tmp_path)
    book = load_workbook(path)
    if change == "rename":
        book["部门"].title = "其他部门"
    elif change == "hide":
        book["部门"].sheet_state = "hidden"
    else:
        book.move_sheet("部门", offset=-1)
    book.save(path)
    book.close()
    with pytest.raises(EltError) as raised:
        save_office_file_elt(
            relative,
            tenant_id=3,
            owner_user_id=4,
            template_index=1,
            parsed=None if change == "reorder" else parsed,
            **({"expected_sheet": "部门"} if change == "reorder" else {}),
        )
    assert raised.value.status_code == 409
    assert "body" not in captured and "submit" not in captured


def test_http_selected_sheet_identity_survives_parse_save_boundary(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.fastapi_routes.platform_shell_routes import router

    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    relative = "uploads/a.xlsx"
    path = _workbook(tmp_path / relative)
    captured = _patch_save(monkeypatch, tmp_path)
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.resolve_session_user",
        lambda _: SimpleNamespace(id=4, tenant_id=3),
    )
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        url = "/api/platform-shell/office/confirm"
        parsed = client.post(url, json={"intent": "elt_parse", "file_path": relative})
        chosen = parsed.json()["data"]["templates"][1]["sheet"]
        book = load_workbook(path)
        book.move_sheet(chosen, offset=-1)
        book.save(path)
        book.close()
        payload = {"intent": "elt_save", "file_path": relative, "expected_sheet": chosen}
        refused = client.post(url, json={**payload, "template_index": 1})
        assert refused.status_code == 409
        assert "body" not in captured and "submit" not in captured
        accepted = client.post(url, json={**payload, "template_index": 0})
        assert accepted.status_code == 200 and accepted.json()["data"]["template_id"] == chosen
        assert captured["submit"]["template_id"] == chosen


def test_recipe_import_honors_selected_sheet(tmp_path, monkeypatch):
    from io import BytesIO

    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    relative = "uploads/recipe.xlsx"
    path = _workbook(tmp_path / relative)
    book = load_workbook(path)
    for row in book.worksheets:
        row["A1"] = "原材料编号"
        row["B1"] = "工艺流程"
    book.save(path)
    book.close()
    parsed = parse_office_file_elt(relative)
    assert parsed["detection"]["document_type"] == "recipe_sheet"
    captured = {}

    def ingest(**kwargs):
        captured.update(kwargs)
        return {"success": True, "ingested": True, "template": {"id": "db:3", "db_id": 3}}, 200

    monkeypatch.setattr(
        "app.application.office_template_ingest_app_service.ingest_office_bytes_to_template_library",
        ingest,
    )
    result = save_office_file_elt(
        relative, tenant_id=1, owner_user_id=2, template_index=1, parsed=parsed
    )
    assert result["status"] == "ingested" and result["template_name"] == "部门"
    assert load_workbook(BytesIO(captured["file_body"])).sheetnames == ["部门"]
    assert captured["field_override"] is None
    from types import SimpleNamespace

    from app.domain.shared_services.tools_workflow_excel_ocr_ops import (
        _registered_router_excel_import,
    )

    monkeypatch.setattr(
        "app.infrastructure.auth.agent_mod_scope._bound_actor",
        lambda _: SimpleNamespace(id=2, tenant_id=1),
    )
    captured.clear()
    chat = _registered_router_excel_import(
        "office_stage", {}, {"tenant_id": 1}, "", f"@{relative} 工作表：部门 导入数据库"
    )
    assert chat["success"] is False and "办公文件面板" in chat["response"]
    assert not captured


@pytest.mark.parametrize(
    ("receipt", "code", "expected"),
    [
        ({"success": True, "ingested": False}, 200, "failed"),
        ({"success": True, "ingested": True}, 200, "unknown"),
        ({"success": True, "ingested": True, "template": {"id": 9}}, 500, "failed"),
    ],
)
def test_recipe_template_status_requires_persistence_receipt(
    tmp_path, monkeypatch, receipt, code, expected
):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    relative = "uploads/recipe.xlsx"
    _workbook(tmp_path / relative)
    parsed = parse_office_file_elt(relative)
    parsed["detection"]["document_type"] = "recipe_sheet"
    monkeypatch.setattr(
        "app.application.office_template_ingest_app_service.ingest_office_bytes_to_template_library",
        lambda **_: (receipt, code),
    )
    result = save_office_file_elt(relative, tenant_id=1, owner_user_id=2, parsed=parsed)
    assert result["status"] == result["auto_ingest"]["status"] == expected


@pytest.mark.parametrize("missing", ["status", "approval_request_id", "batch_id"])
def test_office_chat_marks_incomplete_approval_receipt_unknown(tmp_path, monkeypatch, missing):
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    relative = "uploads/a.xlsx"
    _workbook(tmp_path / relative)
    _patch_save(monkeypatch, tmp_path)
    receipt = {"status": "awaiting_approval", "batch_id": "b1", "approval_request_id": "a1"}
    del receipt[missing]
    monkeypatch.setattr(
        "app.application.elt.docking_approval.submit_docking_write", lambda **_: receipt
    )
    reply = office_chat_elt_reply(f"@{relative} 导入数据库", {"tenant_id": 1, "user_id": 2})
    assert not reply["success"] and "已提交审批" not in reply["response"]
    assert reply["execution_state"] == "unknown" and reply["reconciliation_required"]
    assert reply["data"].get(missing) is None


def test_office_elt_tool_is_not_cut_at_8s():
    assert named_tool_timeout_seconds("parse_office_file") is None
    assert named_tool_timeout_seconds("office_parse_elt") is None
    assert named_tool_timeout_seconds("data_docking") is None
    assert named_tool_timeout_seconds("elt_preview") is None
    assert named_tool_timeout_seconds("other_tool") == 8


def test_save_fixture_restores_providers_and_consumer_alias_on_failure(tmp_path, monkeypatch):
    from app.application.elt import auto_ingest_service, docking_approval, service
    from app.db import session

    original = (
        auto_ingest_service.get_auto_ingest_service,
        service.get_elt_service,
        session.get_db,
        docking_approval.submit_docking_write,
        docking_approval.get_auto_ingest_service,
    )
    with pytest.raises(RuntimeError, match="fixture interrupted"), monkeypatch.context() as scoped:
        _patch_save(scoped, tmp_path)
        assert docking_approval.get_auto_ingest_service is original[4]
        raise RuntimeError("fixture interrupted")
    assert (
        auto_ingest_service.get_auto_ingest_service,
        service.get_elt_service,
        session.get_db,
        docking_approval.submit_docking_write,
        docking_approval.get_auto_ingest_service,
    ) == original


def test_attendance_confirmation_checks_the_selected_workbook_before_approval(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.fastapi_routes.platform_shell_routes import router

    actor = None
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.resolve_session_user", lambda _: actor
    )

    def legacy_write(*args, **kwargs):
        pytest.fail("legacy attendance write must not be called")

    monkeypatch.setattr(
        "app.application.attendance_import_app_service.import_attendance_workbook", legacy_write
    )
    path = _workbook(tmp_path / "uploads/mixed.xlsx")
    workbook = load_workbook(path)
    sheet = workbook.worksheets[0]
    sheet.title = "每日统计"
    sheet.delete_rows(1, 2)
    sheet.append(["姓名", "日期", "工号", "上班时间"])
    sheet.append(["张三", "2025-02-03", "E1", "09:00"])
    monthly = workbook.create_sheet("月历")
    monthly.append(["2026年2月考勤表"])
    monthly.append(["姓名", *range(1, 29)])
    monthly.append(["张三", "√"])
    workbook.save(path)
    workbook.close()
    captured = _patch_save(monkeypatch, tmp_path)
    app = FastAPI()
    app.include_router(router)
    payload = {"intent": "attendance", "file_path": "uploads/mixed.xlsx", "source_name": "ignored"}
    url = "/api/platform-shell/office/confirm"
    with TestClient(app) as client:
        assert client.post(url, json=payload).status_code == 401
        assert "body" not in captured and "submit" not in captured
        actor = SimpleNamespace(id=4, tenant_id=3)
        refused = client.post(url, json={**payload, "template_index": 1, "expected_sheet": "部门"})
        assert refused.status_code == 409
        assert client.post(url, json={**payload, "template_index": 99}).status_code == 409
        assert "body" not in captured and "submit" not in captured
        accepted = client.post(
            url, json={**payload, "template_index": 0, "expected_sheet": "每日统计"}
        )
        assert accepted.status_code == 200
        assert accepted.json()["data"]["status"] == "awaiting_approval"
        assert captured["preview_target"] == "attendance"
        assert captured["submit"]["template_id"] == "每日统计"
        assert captured["submit"]["owner_user_id"] == 4
        assert captured["submit"]["tenant_id"] == 3
        assert captured["started"] == []
        matrix = client.post(url, json={**payload, "template_index": 2, "expected_sheet": "月历"})
        assert matrix.status_code == 200
        assert matrix.json()["data"]["status"] == "awaiting_approval"
        assert captured["submit"]["template_id"] == "月历"
        assert captured["preview_target"] == "attendance"
        whole_file = client.post(url, json=payload)
        assert whole_file.status_code == 200
        assert whole_file.json()["data"]["status"] == "awaiting_approval"
        assert captured["submit"]["template_id"] == ""
        assert captured["preview_target"] == "attendance"


@pytest.mark.parametrize("kind", ["renamed_text", "truncated_archive", "other_archive", "csv"])
def test_attendance_refuses_unreadable_or_unsupported_files_before_approval(
    tmp_path, monkeypatch, kind
):
    from types import SimpleNamespace
    from zipfile import ZipFile

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.fastapi_routes.platform_shell_routes import router

    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.resolve_session_user",
        lambda _: SimpleNamespace(id=4, tenant_id=3),
    )
    captured = _patch_save(monkeypatch, tmp_path)
    path = tmp_path / ("attendance.csv" if kind == "csv" else "attendance.xlsx")
    if kind == "other_archive":
        with ZipFile(path, "w") as archive:
            archive.writestr("readme.txt", "ordinary archive")
    elif kind == "truncated_archive":
        path.write_bytes(b"PK\x03\x04truncated")
    else:
        path.write_text("姓名,日期,工号,上班时间\n张三,2025-02-03,E1,09:00", encoding="utf-8")
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        response = client.post(
            "/api/platform-shell/office/confirm",
            json={"intent": "attendance", "file_path": path.name, "template_index": 0},
        )
    assert response.status_code == (409 if kind == "csv" else 400)
    assert response.json()["detail"]
    assert "body" not in captured and "submit" not in captured
