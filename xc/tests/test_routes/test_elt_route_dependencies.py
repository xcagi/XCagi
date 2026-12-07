"""The independently mounted ELT routers share the workflow tool's availability policy."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.application.elt.errors import EltError
from app.domain.shared_services.tools_workflow_elt import _elt_enabled
from app.fastapi_routes import elt, elt_auto_ingest

PATHS = ("/api/elt/capabilities", "/api/elt/auto-ingest/batches")


@pytest.fixture
def elt_app():
    app = FastAPI()

    def reject_read():
        raise EltError("READ_CONFLICT", "read conflict", status_code=409)

    for module in (elt, elt_auto_ingest):
        app.include_router(module.router)
        app.dependency_overrides[module._read] = reject_read
    return app


@pytest.mark.parametrize(
    "flag,sku,enabled,code,status",
    [
        ("", "personal", False, "ELT_CENTER_DISABLED", 403),
        ("unknown", "enterprise", False, "ELT_CENTER_DISABLED", 403),
        ("True", "personal", False, "ELT_ENTERPRISE_REQUIRED", 403),
        (" yEs ", "enterprise", True, "READ_CONFLICT", 409),
    ],
)
def test_http_and_tool_agree_on_availability(
    elt_app, monkeypatch, flag, sku, enabled, code, status
):
    monkeypatch.setenv("FHD_ELT_CENTER_ENABLED", flag)
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", sku)
    assert _elt_enabled() is enabled
    with TestClient(elt_app) as client:
        for path in PATHS:
            response = client.get(path)
            assert response.status_code == status
            assert response.json()["detail"]["code"] == code


@pytest.mark.parametrize("dependency", ["_feature_gate", "_error_boundary"])
def test_router_dependency_overrides_remain_independent(elt_app, monkeypatch, dependency):
    monkeypatch.setenv("FHD_ELT_CENTER_ENABLED", "1")
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")

    def reject_override():
        raise HTTPException(503, "primary router override")

    elt_app.dependency_overrides[getattr(elt, dependency)] = reject_override
    with TestClient(elt_app) as client:
        assert client.get(PATHS[0]).status_code == 503
        assert client.get(PATHS[1]).status_code == 409


@pytest.mark.parametrize("module", [elt, elt_auto_ingest])
def test_router_owner_id_uses_the_original_session_fields(module):
    assert module._user_id(SimpleNamespace(id=0, user_id=12)) == 0
    assert module._user_id(SimpleNamespace(id=None, user_id="12")) == 12
    with pytest.raises(HTTPException) as missing:
        module._user_id(SimpleNamespace())
    assert missing.value.status_code == 401
    assert missing.value.detail["code"] == "ELT_USER_REQUIRED"
