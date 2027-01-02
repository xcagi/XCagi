"""获客表单到内部客服 pipeline 的闭环回归测试。"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.shared_services.user_cs_landing_crm import apply_landing_submission_to_funnel
from app.domain.shared_services.user_cs_pipeline import load_pipeline, save_pipeline

FHD_ROOT = Path(__file__).resolve().parents[2]


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_landing_submission_preserves_intake_fields_and_finalizes(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))

    doc = apply_landing_submission_to_funnel(
        {
            "market_user_id": 9101,
            "landing_contact_id": 7788,
            "audit_code": "XC-007788",
            "name": "张三",
            "email": "lead@example.com",
            "phone": "13800000000",
            "company": "成都路演客户有限公司",
            "message": "想演示获客工单闭环",
            "desktop_os": "mac",
            "need_mobile": True,
            "submitted_at": "2026-07-27T12:00:00+00:00",
            "intake_source": "offline_event",
            "campaign": "brand_acquisition_2026",
            "medium": "qr",
            "content": "event_offline",
            "privacy_agreed": True,
            "privacy_version": "2026-06-20",
            "privacy_url": "/privacy.html",
            "privacy_agreed_at": "2026-07-27T12:00:00+00:00",
        },
        notify_wechat=False,
    )

    saved = load_pipeline(9101)
    assert doc["stage"] == "intake_done"
    assert saved["stage"] == "intake_done"
    assert saved["intake_form"]["company"] == "成都路演客户有限公司"
    assert saved["intake_form"]["campaign"] == "brand_acquisition_2026"
    assert saved["intake_form"]["medium"] == "qr"
    assert saved["intake_form"]["content"] == "event_offline"
    assert saved["intake_form"]["privacy_agreed"] is True
    assert saved["intake_form"]["privacy_version"] == "2026-06-20"
    assert saved["intake_form"]["privacy_url"] == "/privacy.html"
    assert saved["intake_form"]["privacy_agreed_at"] == "2026-07-27T12:00:00+00:00"
    assert saved["intake_form"]["audit_code"] == "XC-007788"
    assert saved["intake_submitted_at"] == "2026-07-27T12:00:00+00:00"
    assert saved["landing_contact_id"] == 7788
    from app.domain.shared_services.user_cs_crm_store import get_opportunity_by_market_user

    assert not saved["erp_customer_id"]
    assert saved["crm_opportunity_id"] == get_opportunity_by_market_user(9101)["id"]
    assert saved["crm_funnel_synced_at"]


def test_user_customer_service_employee_supports_acquisition_actions():
    module = _load_module(
        FHD_ROOT
        / "mods"
        / "_employees"
        / "user-customer-service-officer"
        / "backend"
        / "employees"
        / "user_customer_service_officer.py",
        "user_customer_service_officer_test",
    )

    status = module.run({"action": "status"}, {})
    assert status["ok"] is True
    assert status["status"] == "ready"

    demand = module.run(
        {
            "action": "demand_intake",
            "brief": "客户想把 Excel、微信跟进和结果回执串起来。",
            "client_name": "王总",
            "form_url": "https://xiu-ci.com/contact.html?market_user_id=9102",
            "channel": "wechat",
        },
        {},
    )
    assert demand["ok"] is True
    assert demand["items"][0]["form_url"].endswith("market_user_id=9102")
    assert "未发送客户消息" in demand["summary"]

    ticket = module.run(
        {
            "ticket": {
                "id": "T-1",
                "issue": "客户询问安装包",
                "knowledge_sources": ["release-note"],
                "severity": "normal",
            }
        },
        {},
    )
    assert ticket["ok"] is True
    assert ticket["status"] == "approved"


def _bridge_client(module_name: str):
    module = _load_module(
        FHD_ROOT
        / "mods"
        / "bridge"
        / "xcagi-customer-service-bridge"
        / "backend"
        / "blueprints.py",
        module_name,
    )
    app = FastAPI()
    module.register_fastapi_routes(app, "xcagi-customer-service-bridge")
    return module, TestClient(app)


def test_demand_intake_failure_does_not_mark_pipeline(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    uid = 9201
    doc = load_pipeline(uid)
    doc["stage"] = "intake_done"
    save_pipeline(doc)
    module, client = _bridge_client("user_cs_bridge_failure_test")

    async def fake_employee(_: dict[str, Any]) -> dict[str, Any]:
        return {"success": True, "data": {"ok": False, "error": "missing_ticket"}}

    monkeypatch.setattr(module, "_run_user_cs_employee", fake_employee)
    res = client.post(
        "/api/mod/xcagi-customer-service-bridge/user-cs/demand-intake",
        json={
            "brief": "路演获客测试",
            "client_name": "测试客户",
            "form_url": "https://xiu-ci.com",
            "market_user_id": uid,
        },
    )

    body = res.json()
    saved = load_pipeline(uid)
    assert body["success"] is False
    assert body["data"]["ok"] is False
    assert saved["intake_sent"] is False
    assert saved["stage"] == "intake_done"


@pytest.mark.parametrize(
    ("stage", "already_sent"), [("connected", False), ("intake_done", False), ("intake_done", True)]
)
def test_demand_intake_draft_preserves_delivery_record(tmp_path, monkeypatch, stage, already_sent):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    uid = 9202
    doc = load_pipeline(uid)
    doc.update(stage=stage, intake_sent=already_sent)
    if already_sent:
        doc["timeline"].append({"stage": "intake", "source": "intake_notice"})
    save_pipeline(doc)
    before = load_pipeline(uid)
    _, client = _bridge_client("user_cs_bridge_success_test")
    res = client.post(
        "/api/mod/xcagi-customer-service-bridge/user-cs/demand-intake",
        json={
            "brief": "路演获客测试",
            "client_name": "测试客户",
            "form_url": "https://xiu-ci.com",
            "market_user_id": uid,
        },
    )

    body = res.json()
    saved = load_pipeline(uid)
    assert body["success"] is True
    assert body["data"]["form_url"].startswith("https://xiu-ci.com/contact.html?")
    assert "market_user_id=9202" in body["data"]["form_url"]
    assert body["data"]["status"] == "drafted"
    assert body["data"]["items"][0]["message_text"]
    assert body["data"]["ready_for_send"] and body["data"]["side_effects"] == []
    assert saved == before


@pytest.mark.parametrize("uid,lead,company", [(45, 18, "虚构北方设备"), (81, 27, "虚构南方书店")])
def test_intake_replay_keeps_original_stage_and_never_infers_contact(
    tmp_path, monkeypatch, uid, lead, company
):
    from types import SimpleNamespace
    from app.domain.shared_services import user_cs_demand_form, user_cs_intake_notice
    from app.domain.shared_services.user_cs_pipeline import set_pipeline_stage
    from app.mod_sdk.customer_service.intake import IntakeHandlers

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("INTAKE_WEBHOOK_SECRET", "offline-only")
    notices = []
    monkeypatch.setattr(
        user_cs_intake_notice, "maybe_send_intake_form_notice", lambda *a, **k: notices.append(a)
    )
    services = SimpleNamespace(
        verify_webhook_secret=user_cs_demand_form.verify_webhook_secret,
        apply_landing_submission_to_funnel=apply_landing_submission_to_funnel,
    )
    app = FastAPI()
    app.post("/user-cs/demand-form/sync")(
        IntakeHandlers(services, None, None, None).user_cs_demand_form_sync
    )
    payload = dict(
        market_user_id=uid,
        landing_contact_id=lead,
        company=company,
        desktop_os=None,
        message="仅在原会话核对订单",
        audit_code=f"XC-{lead:06d}",
        intake_source="solutions",
        privacy_agreed=True,
        privacy_version="fixture",
        privacy_agreed_at="2026-08-01T12:00:00Z",
        submitted_at="2026-08-01T12:00:00Z",
    )
    with TestClient(app) as client:

        def submit(**change):
            return client.post(
                "/user-cs/demand-form/sync",
                headers={"x-intake-webhook-secret": "offline-only"},
                json={**payload, **change},
            ).json()

        first = submit()
        assert first["success"] and not notices
        form = first["data"]["pipeline"]["intake_form"]
        assert (
            form["company"] == company
            and form["privacy_agreed"]
            and form["audit_code"] == payload["audit_code"]
        )
        original = set_pipeline_stage(uid, "negotiating")
        assert submit()["data"]["pipeline"] == original
        assert submit(message="更换范围")["success"] is False
        assert submit(landing_contact_id=None)["success"] is False
        assert submit(landing_contact_id=lead + 1)["success"] is False
        assert load_pipeline(uid) == original and not notices
