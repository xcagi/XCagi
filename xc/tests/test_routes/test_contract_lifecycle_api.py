"""合同生命周期 + 电子签 webhook 路由冒烟（FastAPI 版）。

覆盖 ``app.fastapi_routes.contract_lifecycle_api`` 全部 7 条路由：
- GET  /api/contract-lifecycle/esign-channel
- GET  /api/contract-lifecycle/status
- POST /api/contract-lifecycle/transition
- POST /api/contract-lifecycle/esign/start
- GET  /api/contract-lifecycle/esign/sign/{task_id}
- POST /api/contract-lifecycle/esign/sign/{task_id}/complete
- POST /api/contract-lifecycle/esign/webhook

注意：
- 路由函数内部使用延迟导入，monkeypatch 必须打在源模块上
- ``app.infrastructure.esign.esign_adapter`` / ``app.infrastructure.esign.stub_esign_store`` /
  ``app.infrastructure.esign.fadada_fasc_client`` 的签署动作使用测试替身；通道查询调用宿主实现。
"""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes import contract_lifecycle_api as cl_module
from app.infrastructure.esign import esign_adapter
from tests.fixtures.backend_ci_isolation import isolated_login_host_db as isolated_login_host_db

# Short aliases for sys.modules access
_EA = "app.infrastructure.esign.esign_adapter"
_SES = "app.infrastructure.esign.stub_esign_store"
_FFC = "app.infrastructure.esign.fadada_fasc_client"


@pytest.fixture(autouse=True)
def _ensure_esign_mock_modules(monkeypatch):
    """签署操作在本用例内替换，状态查询保留真实宿主实现。"""
    monkeypatch.setattr(esign_adapter, "esign_provider_name", lambda: "stub")
    fake_adapter = MagicMock()
    fake_adapter.parse_webhook.return_value = {"signed": True, "market_user_id": 1}
    monkeypatch.setattr(esign_adapter, "get_esign_adapter", lambda: fake_adapter)

    ses = types.ModuleType(_SES)
    monkeypatch.setitem(sys.modules, _SES, ses)
    ses.verify_sign_token = lambda task_id, token: True
    ses.get_task = lambda task_id: {
        "task_id": task_id,
        "status": "pending",
        "party_b": "乙方公司",
        "market_user_id": 1,
        "subject": "合同签署",
        "party_a": "甲方",
        "amount_cents": 10000,
        "signed_at": None,
        "signer_name": None,
    }
    ses.task_ttl_exceeded = lambda task: False
    ses.complete_task = lambda task_id, signer_name="": None

    ffc = types.ModuleType(_FFC)
    monkeypatch.setitem(sys.modules, _FFC, ffc)
    ffc.verify_fadada_callback_signature = lambda headers, biz_content: False
    ffc.parse_fadada_callback_biz = lambda biz_content: {}


@pytest.fixture
def app_with_router() -> FastAPI:
    app = FastAPI()
    app.include_router(cl_module.router)
    return app


@pytest.fixture
def client(app_with_router: FastAPI) -> TestClient:
    with TestClient(app_with_router, raise_server_exceptions=False) as c:
        yield c


def test_esign_channel_reports_host_capability(
    client: TestClient, isolated_login_host_db, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.db.models.user import User
    from app.db.session import get_host_db
    from app.infrastructure.session.session_manager import SessionManager

    with get_host_db() as db:
        admin = User(username="test-admin", password="unused", role="admin", tier="admin")
        member = User(username="test-member", password="unused", role="user")
        db.add_all([admin, member])
        db.flush()
        sessions = SessionManager()
        admin_id = sessions.create_session_with_db(db, admin.id)["session_id"]
        member_id = sessions.create_session_with_db(db, member.id)["session_id"]

    url = "/api/contract-lifecycle/esign-channel"
    assert client.get(url).status_code == 401
    assert client.get(url, headers={"X-Session-ID": member_id}).status_code == 403
    for configured, provider in (
        (None, "unconfigured"),
        ("stub", "stub"),
        (" FADADA ", "fadada"),
        ("other", "unsupported"),
    ):
        if configured is None:
            monkeypatch.delenv("ESIGN_PROVIDER", raising=False)
        else:
            monkeypatch.setenv("ESIGN_PROVIDER", configured)
        result = client.get(url, headers={"X-Session-ID": admin_id})
        assert result.status_code == 200
        assert result.json() == {
            "provider": provider,
            "needs_fadada": provider == "fadada",
            "available": False,
        }


def test_shared_admin_gates_recheck_original_login(isolated_login_host_db):
    from datetime import timedelta

    from starlette.requests import Request

    from app.db.models.user import Session as UserSession
    from app.db.models.user import User
    from app.db.session import get_host_db
    from app.fastapi_routes.xcmax_admin_auth import (
        require_admin_account_session,
        require_market_admin_session,
    )
    from app.infrastructure.session.session_manager import SessionManager
    from app.utils.time import utc_now_naive

    with get_host_db() as db:
        admin = User(username="audit-live", password="unused", role="admin", tier="admin")
        db.add(admin)
        db.flush()
        user_id = admin.id
        sid = SessionManager().create_session_with_db(db, user_id)["session_id"]
    request = Request({"type": "http", "headers": [(b"x-session-id", sid.encode())]})
    gates = (require_admin_account_session, require_market_admin_session)
    for gate in gates:
        assert gate(request) is None
    with get_host_db() as db:
        db.get(User, user_id).tier = "enterprise"
    for gate in gates:
        assert gate(request).status_code == 403
    with get_host_db() as db:
        row = db.query(UserSession).filter_by(session_id=sid).one()
        row.market_user_id = 71
        row.market_access_token = "test-market-binding"
        db.get(User, user_id).market_user_id = 71
    for gate in gates:
        assert gate(request) is None
    with get_host_db() as db:
        db.get(User, user_id).market_user_id = 72
    for gate in gates:
        assert gate(request).status_code == 403
    with get_host_db() as db:
        admin = db.get(User, user_id)
        admin.market_user_id = 71
        admin.is_active = False
    for gate in gates:
        assert gate(request).status_code == 403
    with get_host_db() as db:
        db.get(User, user_id).is_active = True
        row = db.query(UserSession).filter_by(session_id=sid).one()
        row.expires_at = utc_now_naive() - timedelta(seconds=1)
    for gate in gates:
        assert gate(request).status_code == 403


# ---------------------------------------------------------------------------
# GET /api/contract-lifecycle/status
# ---------------------------------------------------------------------------


def test_contract_status_success(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pipeline = {
        "stage": "contract_pending",
        "username": "张三",
        "erp_customer_name": "测试公司",
        "contract_lifecycle": {
            "status": "esign_pending",
            "esign_task": {"sign_url": "https://sign.example.com/t/abc", "status": "pending"},
        },
        "contract_fields": {"party_a_name": "甲方公司"},
    }
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    r = client.get(
        "/api/contract-lifecycle/status", params={"market_user_id": 1, "username": "张三"}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"]["market_user_id"] == 1
    assert body["data"]["sign_url"] == "https://sign.example.com/t/abc"
    assert body["data"]["party_a_default"] == "甲方公司"


def test_contract_status_no_contract_lifecycle(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pipeline = {"stage": "idle", "username": "李四", "erp_customer_name": "公司B"}
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    r = client.get("/api/contract-lifecycle/status", params={"market_user_id": 2})
    assert r.status_code == 200
    body = r.json()
    assert body["data"]["sign_url"] == ""
    assert body["data"]["party_a_default"] == "公司B"


def test_contract_status_no_esign_task(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pipeline = {"stage": "idle", "username": "王五", "contract_lifecycle": {"status": "draft"}}
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    r = client.get("/api/contract-lifecycle/status", params={"market_user_id": 3})
    assert r.status_code == 200
    assert r.json()["data"]["sign_url"] == ""


def test_contract_status_esign_task_not_dict(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pipeline = {
        "stage": "idle",
        "username": "赵六",
        "contract_lifecycle": {"status": "draft", "esign_task": "not-a-dict"},
    }
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    r = client.get("/api/contract-lifecycle/status", params={"market_user_id": 4})
    assert r.status_code == 200
    assert r.json()["data"]["sign_url"] == ""


def test_contract_status_contract_fields_not_dict(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_pipeline = {
        "stage": "idle",
        "username": "钱七",
        "erp_customer_name": "公司C",
        "contract_lifecycle": {"status": "draft"},
        "contract_fields": "not-a-dict",
    }
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    r = client.get("/api/contract-lifecycle/status", params={"market_user_id": 5})
    assert r.status_code == 200
    assert r.json()["data"]["party_a_default"] == "公司C"


def test_contract_status_missing_market_user_id_returns_422(client: TestClient) -> None:
    r = client.get("/api/contract-lifecycle/status")
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# POST /api/contract-lifecycle/transition
# ---------------------------------------------------------------------------


def test_transition_success(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pipeline = {"stage": "contract_pending", "contract_lifecycle": {"status": "draft"}}
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.transition_contract",
        lambda doc, status, source="", note="": {**doc, "contract_lifecycle": {"status": status}},
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.apply_contract_to_crm_meta", lambda doc: doc
    )
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.save_pipeline", lambda doc: doc
    )
    r = client.post(
        "/api/contract-lifecycle/transition",
        json={"market_user_id": 1, "status": "signing", "username": "张三", "note": "已交签署"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"]["pipeline"]["contract_lifecycle"]["status"] == "signing"


def test_transition_missing_status_returns_422(client: TestClient) -> None:
    r = client.post("/api/contract-lifecycle/transition", json={"market_user_id": 1})
    assert r.status_code == 422


def test_transition_missing_market_user_id_returns_422(client: TestClient) -> None:
    r = client.post("/api/contract-lifecycle/transition", json={"status": "signing"})
    assert r.status_code == 422


def test_transition_empty_status_returns_422(client: TestClient) -> None:
    r = client.post("/api/contract-lifecycle/transition", json={"market_user_id": 1, "status": ""})
    assert r.status_code == 422


def test_transition_with_note(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pipeline = {"stage": "idle", "contract_lifecycle": {"status": "draft"}}

    def fake_transition(doc, status, *, source="", note=""):
        return {**doc, "contract_lifecycle": {"status": status, "note": note}}

    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.transition_contract", fake_transition
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.apply_contract_to_crm_meta", lambda doc: doc
    )
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.save_pipeline", lambda doc: doc
    )
    r = client.post(
        "/api/contract-lifecycle/transition",
        json={"market_user_id": 1, "status": "signing", "note": "审批通过"},
    )
    assert r.status_code == 200
    assert r.json()["data"]["pipeline"]["contract_lifecycle"]["note"] == "审批通过"


# ---------------------------------------------------------------------------
# POST /api/contract-lifecycle/esign/start
# ---------------------------------------------------------------------------


def test_esign_start_success(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(esign_adapter, "esign_channel_status", lambda: {"available": True})
    fake_pipeline = {
        "stage": "contract_pending",
        "erp_customer_name": "乙方公司",
        "payment": {"contract_amount_cents": 50000},
        "contract_lifecycle": {"status": "draft"},
    }

    def fake_start_esign(doc, *, party_a, party_b, amount_cents):
        return {
            **doc,
            "contract_lifecycle": {
                **doc.get("contract_lifecycle", {}),
                "esign_task": {
                    "party_a": party_a,
                    "party_b": party_b,
                    "amount_cents": amount_cents,
                    "status": "pending",
                },
                "status": "esign_pending",
            },
        }

    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.start_esign_flow", fake_start_esign
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.apply_contract_to_crm_meta", lambda doc: doc
    )
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.save_pipeline", lambda doc: doc
    )
    r = client.post(
        "/api/contract-lifecycle/esign/start",
        json={"market_user_id": 1, "party_a": "甲方公司", "party_b": "乙方公司"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"]["pipeline"]["contract_lifecycle"]["esign_task"]["party_a"] == "甲方公司"
    assert body["data"]["pipeline"]["contract_lifecycle"]["esign_task"]["amount_cents"] == 50000


def test_esign_start_no_payment_defaults_amount_to_none(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(esign_adapter, "esign_channel_status", lambda: {"available": True})
    fake_pipeline = {
        "stage": "contract_pending",
        "erp_customer_name": "乙方公司",
        "contract_lifecycle": {"status": "draft"},
    }

    def fake_start_esign(doc, *, party_a, party_b, amount_cents):
        return {**doc, "esign_task": {"amount_cents": amount_cents}}

    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.start_esign_flow", fake_start_esign
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.apply_contract_to_crm_meta", lambda doc: doc
    )
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.save_pipeline", lambda doc: doc
    )
    r = client.post(
        "/api/contract-lifecycle/esign/start", json={"market_user_id": 1, "party_a": "甲方公司"}
    )
    assert r.status_code == 200
    assert r.json()["success"] is True


def test_esign_start_no_party_b_uses_erp_customer_name(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(esign_adapter, "esign_channel_status", lambda: {"available": True})
    fake_pipeline = {
        "stage": "contract_pending",
        "erp_customer_name": "默认乙方",
        "contract_lifecycle": {"status": "draft"},
    }
    captured = {}

    def fake_start_esign(doc, *, party_a, party_b, amount_cents):
        captured["party_b"] = party_b
        return {**doc, "esign_task": {}}

    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.load_pipeline",
        lambda uid, username="": fake_pipeline,
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.start_esign_flow", fake_start_esign
    )
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.apply_contract_to_crm_meta", lambda doc: doc
    )
    monkeypatch.setattr(
        "app.domain.shared_services.user_cs_pipeline.save_pipeline", lambda doc: doc
    )
    r = client.post(
        "/api/contract-lifecycle/esign/start", json={"market_user_id": 1, "party_a": "甲方公司"}
    )
    assert r.status_code == 200
    assert captured["party_b"] == "默认乙方"


@pytest.mark.parametrize("provider", ["", "stub", "fadada", "unknown"])
def test_esign_start_unavailable_does_not_create_pipeline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    from app.application import business_route_facade

    monkeypatch.setenv("ESIGN_PROVIDER", provider)
    load = MagicMock(side_effect=AssertionError("unavailable signing must not load a pipeline"))
    save = MagicMock(side_effect=AssertionError("unavailable signing must not save a pipeline"))
    monkeypatch.setattr(business_route_facade, "load_customer_pipeline", load)
    monkeypatch.setattr(business_route_facade, "save_customer_pipeline", save)

    result = client.post(
        "/api/contract-lifecycle/esign/start",
        json={"market_user_id": 1, "party_a": "甲方公司"},
    )
    assert result.status_code == 503
    assert result.json()["success"] is False
    assert result.json()["code"] == "ESIGN_UNAVAILABLE"
    load.assert_not_called()
    save.assert_not_called()


def test_esign_domain_refuses_placeholder_task() -> None:
    from app.domain.shared_services.contract_lifecycle import start_esign_flow

    original = {"contract_lifecycle": {"status": "signed", "esign_task": {"task_id": "existing"}}}
    with pytest.raises(NotImplementedError):
        start_esign_flow(original, party_a="A", party_b="B", amount_cents=1)
    assert original == {
        "contract_lifecycle": {"status": "signed", "esign_task": {"task_id": "existing"}}
    }


def test_esign_start_missing_party_a_returns_422(client: TestClient) -> None:
    r = client.post("/api/contract-lifecycle/esign/start", json={"market_user_id": 1})
    assert r.status_code == 422


def test_esign_start_missing_market_user_id_returns_422(client: TestClient) -> None:
    r = client.post("/api/contract-lifecycle/esign/start", json={"party_a": "甲方公司"})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# GET /api/contract-lifecycle/esign/sign/{task_id}
# ---------------------------------------------------------------------------


def test_esign_sign_task_success(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: {
        "task_id": task_id,
        "subject": "合同签署",
        "party_a": "甲方",
        "party_b": "乙方",
        "amount_cents": 10000,
        "status": "pending",
        "signed_at": None,
        "signer_name": None,
    }
    sys.modules[_SES].task_ttl_exceeded = lambda task: False
    r = client.get("/api/contract-lifecycle/esign/sign/task1", params={"token": "tok123"})
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"]["task_id"] == "task1"
    assert body["data"]["party_a"] == "甲方"


def test_esign_sign_task_non_stub_provider_returns_400(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "fadada"
    r = client.get("/api/contract-lifecycle/esign/sign/task1", params={"token": "tok123"})
    assert r.status_code == 400
    assert "非自建电子签" in r.json()["error"]


def test_esign_sign_task_invalid_token_returns_403(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: False
    r = client.get("/api/contract-lifecycle/esign/sign/task1", params={"token": "bad-token"})
    assert r.status_code == 403
    assert "链接无效或已过期" in r.json()["error"]


def test_esign_sign_task_not_found_returns_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: None
    r = client.get("/api/contract-lifecycle/esign/sign/nonexistent", params={"token": "tok"})
    assert r.status_code == 404
    assert "签署任务不存在" in r.json()["error"]


def test_esign_sign_task_expired_returns_410(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: {"task_id": task_id, "status": "pending"}
    sys.modules[_SES].task_ttl_exceeded = lambda task: True
    r = client.get("/api/contract-lifecycle/esign/sign/task1", params={"token": "tok"})
    assert r.status_code == 410
    assert "已过期" in r.json()["error"]


# ---------------------------------------------------------------------------
# POST /api/contract-lifecycle/esign/sign/{task_id}/complete
# ---------------------------------------------------------------------------


def test_esign_sign_complete_success(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: {
        "task_id": task_id,
        "status": "pending",
        "party_b": "乙方公司",
        "market_user_id": 1,
    }
    sys.modules[_SES].task_ttl_exceeded = lambda task: False
    sys.modules[_SES].complete_task = lambda task_id, signer_name="": None
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.handle_esign_webhook",
        lambda payload, **_confirmation: {"success": True},
    )
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete",
        json={"token": "tok123", "agree": True, "signer_name": "张三"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"]["signed"] is True
    assert body["data"]["signer_name"] == "张三"


def test_esign_sign_complete_non_stub_returns_400(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "fadada"
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete", json={"token": "tok", "agree": True}
    )
    assert r.status_code == 400
    assert "非自建电子签" in r.json()["error"]


def test_esign_sign_complete_not_agreed_returns_400(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete", json={"token": "tok", "agree": False}
    )
    assert r.status_code == 400
    assert "同意条款" in r.json()["error"]


def test_esign_sign_complete_invalid_token_returns_403(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: False
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete", json={"token": "bad", "agree": True}
    )
    assert r.status_code == 403
    assert "链接无效或已过期" in r.json()["error"]


def test_esign_sign_complete_task_not_found_returns_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: None
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete", json={"token": "tok", "agree": True}
    )
    assert r.status_code == 404
    assert "签署任务不存在" in r.json()["error"]


def test_esign_sign_complete_task_expired_returns_410(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: {"task_id": task_id, "status": "pending"}
    sys.modules[_SES].task_ttl_exceeded = lambda task: True
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete", json={"token": "tok", "agree": True}
    )
    assert r.status_code == 410
    assert "已过期" in r.json()["error"]


def test_esign_sign_complete_already_signed_returns_200(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: {
        "task_id": task_id,
        "status": "signed",
        "market_user_id": 1,
    }
    sys.modules[_SES].task_ttl_exceeded = lambda task: False
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.handle_esign_webhook",
        lambda payload, **_confirmation: {"success": True},
    )
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete", json={"token": "tok", "agree": True}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["success"] is True
    assert body["data"]["already_signed"] is True


def test_esign_sign_complete_no_signer_name_uses_party_b(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: {
        "task_id": task_id,
        "status": "pending",
        "party_b": "乙方公司",
        "market_user_id": 1,
    }
    sys.modules[_SES].task_ttl_exceeded = lambda task: False
    sys.modules[_SES].complete_task = lambda task_id, signer_name="": None
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.handle_esign_webhook",
        lambda payload, **_confirmation: {"success": True},
    )
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete", json={"token": "tok", "agree": True}
    )
    assert r.status_code == 200
    assert r.json()["data"]["signer_name"] == "乙方公司"


def test_esign_sign_complete_no_signer_name_no_party_b_returns_400(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: {
        "task_id": task_id,
        "status": "pending",
        "market_user_id": 1,
    }
    sys.modules[_SES].task_ttl_exceeded = lambda task: False
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete", json={"token": "tok", "agree": True}
    )
    assert r.status_code == 400
    assert "签署人姓名" in r.json()["error"]


def test_esign_sign_complete_webhook_failure_returns_400(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    sys.modules[_SES].verify_sign_token = lambda task_id, token: True
    sys.modules[_SES].get_task = lambda task_id: {
        "task_id": task_id,
        "status": "pending",
        "party_b": "乙方",
        "market_user_id": 1,
    }
    sys.modules[_SES].task_ttl_exceeded = lambda task: False
    sys.modules[_SES].complete_task = lambda task_id, signer_name="": None
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.handle_esign_webhook",
        lambda payload, **_confirmation: {"success": False, "error": "保存失败"},
    )
    r = client.post(
        "/api/contract-lifecycle/esign/sign/task1/complete",
        json={"token": "tok", "agree": True, "signer_name": "张三"},
    )
    assert r.status_code == 400
    assert r.json()["success"] is False


def test_esign_sign_complete_missing_token_returns_422(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_EA].esign_provider_name = lambda: "stub"
    r = client.post("/api/contract-lifecycle/esign/sign/task1/complete", json={"agree": True})
    assert r.status_code == 422


# ---------------------------------------------------------------------------
# POST /api/contract-lifecycle/esign/webhook
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("notification", [{}, {"signed": False}, {"status": "pending"}])
def test_unverified_notification_does_not_dispatch(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, notification
) -> None:
    handler = MagicMock()
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.handle_esign_webhook", handler
    )
    result = client.post("/api/contract-lifecycle/esign/webhook", json=notification)
    assert result.status_code == 403
    handler.assert_not_called()


def test_manual_correction_requires_separate_signing_confirmation() -> None:
    from pydantic import ValidationError

    from app.schemas.contract_lifecycle_schemas import ContractTransitionBody

    with pytest.raises(ValidationError):
        ContractTransitionBody(market_user_id=1, status="signed")


@pytest.mark.parametrize(
    ("field", "value"),
    [("task_id", "other"), ("provider", "other"), ("status", "cancelled"), ("market_user_id", 2)],
)
def test_original_task_matching_is_read_only(field, value) -> None:
    from app.domain.shared_services.contract_lifecycle import _registered_signing_task

    task = {"task_id": "registered", "provider": "stub", "status": "pending", "market_user_id": 1}
    document = {"market_user_id": 1, "contract_lifecycle": {"esign_task": task}}
    assert _registered_signing_task(document, uid=1, task_id="registered", provider="stub") == task
    other = {**task, field: value}
    document["contract_lifecycle"] = {"esign_task": other}
    with pytest.raises(ValueError):
        _registered_signing_task(document, uid=1, task_id="registered", provider="stub")
    assert document["contract_lifecycle"] == {"esign_task": other}


def test_original_task_rejects_a_different_document_owner() -> None:
    from app.domain.shared_services.contract_lifecycle import _registered_signing_task

    task = {"task_id": "registered", "provider": "stub", "status": "pending"}
    document = {"market_user_id": 1, "contract_lifecycle": {"esign_task": task}}
    with pytest.raises(ValueError):
        _registered_signing_task(document, uid=2, task_id="registered", provider="stub")
    assert task["status"] == "pending"


def test_replacement_signing_task_starts_unconfirmed() -> None:
    from app.domain.shared_services.contract_lifecycle import start_esign_flow

    original = {"contract_lifecycle": {"status": "signed"}}
    pending = start_esign_flow(original, party_a="A", party_b="B", amount_cents=None)
    assert original["contract_lifecycle"]["status"] == "signed"
    assert pending["contract_lifecycle"]["status"] == "esign_pending"
    assert pending["contract_lifecycle"]["esign_task"]["status"] == "pending"


def test_esign_webhook_fadada_header_routes_to_fadada_handler(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_FFC].verify_fadada_callback_signature = lambda headers, biz_content: False
    r = client.post(
        "/api/contract-lifecycle/esign/webhook",
        content=b"bizContent=test",
        headers={"Content-Type": "application/x-www-form-urlencoded", "X-FASC-App-Id": "app123"},
    )
    assert r.status_code == 403


def test_esign_webhook_form_urlencoded_routes_to_fadada(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_FFC].verify_fadada_callback_signature = lambda headers, biz_content: False
    r = client.post(
        "/api/contract-lifecycle/esign/webhook",
        data={"bizContent": "test"},
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status_code == 403


def test_esign_webhook_fadada_valid_signature(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_FFC].verify_fadada_callback_signature = lambda headers, biz_content: True
    sys.modules[_FFC].parse_fadada_callback_biz = lambda biz_content: {"action": "sign_complete"}
    fake_adapter = MagicMock()
    fake_adapter.parse_webhook.return_value = {"signed": True, "market_user_id": 1}
    sys.modules[_EA].get_esign_adapter = lambda: fake_adapter
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.handle_esign_webhook",
        lambda payload, **_confirmation: {"success": True},
    )
    r = client.post(
        "/api/contract-lifecycle/esign/webhook",
        data={"bizContent": "test-biz"},
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-FASC-App-Id": "app123",
            "X-FASC-Event": "SIGN_EVENT",
        },
    )
    assert r.status_code == 200
    assert "success" in r.text


def test_esign_webhook_fadada_handle_failure_returns_400(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sys.modules[_FFC].verify_fadada_callback_signature = lambda headers, biz_content: True
    sys.modules[_FFC].parse_fadada_callback_biz = lambda biz_content: {}
    fake_adapter = MagicMock()
    fake_adapter.parse_webhook.return_value = {"signed": False}
    sys.modules[_EA].get_esign_adapter = lambda: fake_adapter
    monkeypatch.setattr(
        "app.domain.shared_services.contract_lifecycle.handle_esign_webhook",
        lambda payload, **_confirmation: {"success": False, "error": "处理失败"},
    )
    r = client.post(
        "/api/contract-lifecycle/esign/webhook",
        data={"bizContent": "test"},
        headers={"Content-Type": "application/x-www-form-urlencoded", "X-FASC-App-Id": "app123"},
    )
    assert r.status_code == 400


# ---------------------------------------------------------------------------
# _require_admin_session unit tests (via esign-channel endpoint)
# ---------------------------------------------------------------------------


def test_require_admin_session_no_session_id(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "app.fastapi_routes.domains.misc.helpers._session_id_from_request", lambda request: ""
    )
    r = client.get("/api/contract-lifecycle/esign-channel")
    assert r.status_code == 401


def test_require_admin_session_non_admin(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "app.fastapi_routes.domains.misc.helpers._session_id_from_request", lambda request: "sid123"
    )
    monkeypatch.setattr(
        "app.application.session_account_meta.load_session_account_meta",
        lambda sid, **_: {"account_kind": "personal"},
    )
    r = client.get("/api/contract-lifecycle/esign-channel")
    assert r.status_code == 403


def test_require_admin_session_admin_passes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
        lambda request: "sid-admin",
    )
    monkeypatch.setattr(
        "app.application.session_account_meta.load_session_account_meta",
        lambda sid, **_: {"account_kind": "admin"},
    )
    r = client.get("/api/contract-lifecycle/esign-channel")
    assert r.status_code == 200


def test_require_admin_session_meta_returns_none(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
        lambda request: "sid-unknown",
    )
    monkeypatch.setattr(
        "app.application.session_account_meta.load_session_account_meta", lambda sid, **_: None
    )
    r = client.get("/api/contract-lifecycle/esign-channel")
    assert r.status_code == 403
