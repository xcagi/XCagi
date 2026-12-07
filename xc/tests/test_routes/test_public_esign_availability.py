from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.application import contract_lifecycle_app_service
from app.fastapi_routes.contract_lifecycle_api import router
from app.infrastructure.esign import esign_adapter, stub_esign_store


@pytest.mark.parametrize("method", ["GET", "POST"])
@pytest.mark.parametrize("unavailable", ["provider", "verifier", "task_store", "expiry_check"])
def test_public_signing_fails_closed_before_any_write(monkeypatch, method, unavailable):
    monkeypatch.setenv("ESIGN_PROVIDER", "stub")
    if unavailable != "provider":
        monkeypatch.setattr(esign_adapter, "esign_provider_name", lambda: "stub")
    if unavailable in {"task_store", "expiry_check"}:
        monkeypatch.setattr(stub_esign_store, "verify_sign_token", lambda *_: True)
    if unavailable == "expiry_check":
        monkeypatch.setattr(stub_esign_store, "get_task", lambda _: {"task_id": "offline"})
    complete = Mock(side_effect=AssertionError("unexpected write"))
    notify = Mock(side_effect=AssertionError("unexpected lifecycle change"))
    monkeypatch.setattr(stub_esign_store, "complete_task", complete)
    monkeypatch.setattr(contract_lifecycle_app_service, "handle_esign_webhook", notify)

    app = FastAPI()
    app.include_router(router)
    url = "/api/contract-lifecycle/esign/sign/offline"
    with TestClient(app, raise_server_exceptions=False) as client:
        if method == "GET":
            response = client.get(url, params={"token": "offline"})
        else:
            response = client.post(url + "/complete", json={"token": "offline", "agree": True})
    assert response.status_code == 503
    assert response.json()["code"] == "ESIGN_UNAVAILABLE"
    assert response.json()["success"] is False and "data" not in response.json()
    complete.assert_not_called()
    notify.assert_not_called()

@pytest.mark.parametrize(("stage", "status"), [
    ("business_parser", 503), ("adapter", 503), ("callback_parser", 503),
    ("invalid_payload", 400), ("unexpected_shape", 400),
])
def test_verified_callback_only_reaches_business_after_full_decoding(monkeypatch, stage, status):
    from app.infrastructure.esign import fadada_fasc_client

    def unavailable(*args):
        raise NotImplementedError

    def invalid(*args):
        raise ValueError("provider details must not be returned")

    monkeypatch.setattr(fadada_fasc_client, "verify_fadada_callback_signature", lambda *_: True)
    monkeypatch.setattr(fadada_fasc_client, "parse_fadada_callback_biz",
                        unavailable if stage == "business_parser" else lambda *_: {})
    adapter = Mock()
    adapter.parse_webhook.side_effect = {
        "callback_parser": unavailable, "invalid_payload": invalid, "unexpected_shape": lambda *_: [],
    }.get(stage)
    monkeypatch.setattr(esign_adapter, "get_esign_adapter",
                        unavailable if stage == "adapter" else lambda: adapter)
    change = Mock(side_effect=AssertionError("unparsed callback must not change a contract"))
    monkeypatch.setattr(contract_lifecycle_app_service, "handle_esign_webhook", change)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/contract-lifecycle/esign/webhook", data={"bizContent": "{}"})
    assert response.status_code == status and response.json()["success"] is False
    assert "provider details" not in response.text
    change.assert_not_called()


def test_local_signing_store_unavailable_during_completion(monkeypatch):
    task = {"task_id": "offline", "status": "pending", "party_b": "测试", "market_user_id": 1}
    monkeypatch.setattr(esign_adapter, "esign_provider_name", lambda: "stub")
    monkeypatch.setattr(stub_esign_store, "verify_sign_token", lambda *_: True)
    monkeypatch.setattr(stub_esign_store, "get_task", lambda *_: task)
    monkeypatch.setattr(stub_esign_store, "task_ttl_exceeded", lambda _: False)
    monkeypatch.setattr(contract_lifecycle_app_service, "handle_esign_webhook",
                        lambda *a, complete_local_task, **k: complete_local_task())
    app = FastAPI()
    app.include_router(router)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/contract-lifecycle/esign/sign/offline/complete",
                               json={"token": "offline", "agree": True})
    assert response.status_code == 503 and response.json()["code"] == "ESIGN_UNAVAILABLE"
    assert task["status"] == "pending"
