"""employee_pack 安装后热加载路由与 registry。"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.infrastructure.mods.employee_registry  # force real module load before stub injection
import app.infrastructure.mods.mod_manager  # force real module load before stub injection
import app.mod_sdk.employee_runtime  # force real module load before stub injection


def _minimal_pack(parent: Path, pack_id: str) -> Path:
    pack_dir = parent / "_employees" / pack_id
    pack_dir.mkdir(parents=True)
    (pack_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": pack_id,
                "name": "Test Employee",
                "artifact": "employee_pack",
                "scope": "global",
                "backend": {"entry": "blueprints"},
            }
        ),
        encoding="utf-8",
    )
    backend = pack_dir / "backend"
    backend.mkdir()
    (backend / "blueprints.py").write_text(
        """def register_fastapi_routes(app, pack_id):
    @app.get(f"/api/test-employee/{pack_id}/ping")
    def _ping():
        return {"ok": True, "pack_id": pack_id}
""",
        encoding="utf-8",
    )
    return pack_dir


@pytest.fixture()
def employee_mods_root(tmp_path, monkeypatch):
    mods_root = tmp_path / "mods"
    mods_root.mkdir()
    monkeypatch.setenv("XCAGI_MODS_ROOT", str(mods_root))
    from app.infrastructure.mods import employee_registry as er
    from app.infrastructure.mods import mod_manager as mm

    er._registry.clear()
    mm._mod_manager = None
    mm._employee_pack_routes_registered.clear()
    return mods_root


def test_refresh_after_install_registers_routes(employee_mods_root, monkeypatch):
    pack_id = "csv-full-read-employee"
    _minimal_pack(employee_mods_root, pack_id)

    app = FastAPI()
    monkeypatch.setattr("app.fastapi_app.get_fastapi_app", lambda: app)

    from app.infrastructure.mods import mod_manager as mm

    mm._employee_pack_routes_registered.clear()

    from app.mod_sdk.employee_runtime import refresh_employee_pack_runtime

    refresh_employee_pack_runtime(pack_id)
    assert pack_id in mm._employee_pack_routes_registered


def test_register_employee_pack_routes_skips_duplicate(employee_mods_root, monkeypatch):
    pack_id = "csv-full-read-employee"
    _minimal_pack(employee_mods_root, pack_id)
    app = FastAPI()
    monkeypatch.setattr("app.fastapi_app.get_fastapi_app", lambda: app)

    from app.infrastructure.mods import mod_manager as mm
    from app.infrastructure.mods.mod_manager import get_mod_manager, register_employee_pack_routes

    mm._employee_pack_routes_registered.clear()
    assert register_employee_pack_routes(app, get_mod_manager(), pack_id) is True
    assert register_employee_pack_routes(app, get_mod_manager(), pack_id) is True
    assert [route.path for route in app.routes].count(f"/api/test-employee/{pack_id}/ping") == 1


def test_market_source_and_stale_duty_pack_do_not_start_employee_routes(
    employee_mods_root, monkeypatch
):
    from app.application.employee_runtime import loader
    from app.infrastructure.mods.mod_manager import get_mod_manager, register_employee_pack_routes
    from app.mod_sdk import duty_roster

    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    monkeypatch.setattr(
        duty_roster, "retired_duty_employee_ids", lambda: frozenset({"former-role"})
    )
    market_source = employee_mods_root / "employees" / "store-former-role"
    market_source.parent.mkdir()
    _minimal_pack(employee_mods_root, "store-former-role").rename(market_source)
    _minimal_pack(employee_mods_root, "former-role")

    app = MagicMock()
    manager = get_mod_manager()
    assert loader.resolve_pack_dir("store-former-role") is None
    assert loader.resolve_pack_dir("former-role") is None
    assert not register_employee_pack_routes(app, manager, "store-former-role")
    assert not register_employee_pack_routes(app, manager, "former-role")
    assert app.mock_calls == []


@pytest.fixture()
def reload_client(employee_mods_root, monkeypatch):
    from app.application.employee_runtime import triggers
    from app.fastapi_routes.mod_store_routes import router
    from app.middleware.csrf import CSRFMiddleware
    from app.mod_sdk import employee_pack_locations, employee_tool_registry

    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "personal")
    monkeypatch.setattr(employee_pack_locations, "admin_employee_pack_root", lambda root: None)
    monkeypatch.setattr(triggers, "refresh_employee_triggers", lambda pack_id: {"registered": []})
    monkeypatch.setattr(
        employee_tool_registry, "build_employee_tools_status", lambda: {"registered_tool_count": 42}
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/mod-store")
    app.add_middleware(CSRFMiddleware)
    with TestClient(app) as client:
        client.get("/openapi.json")
        client.headers["X-CSRF-Token"] = client.cookies["csrf_token"]
        yield client


def _reload(client, pack_id=None):
    response = client.post(
        "/api/mod-store/reload-employees", json={"pack_id": pack_id} if pack_id else {}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_batch_partial_repair_and_target_readback(employee_mods_root, reload_client, monkeypatch):
    from app.infrastructure.mods.mod_manager import get_mod_manager
    from app.mod_sdk import duty_roster

    healthy = _minimal_pack(employee_mods_root, "healthy")
    broken = _minimal_pack(employee_mods_root, "broken")
    source = broken / "backend/blueprints.py"
    source.write_text('raise ImportError("missing dependency")')
    workflow = _minimal_pack(employee_mods_root, "workflow-only") / "manifest.json"
    data = json.loads(workflow.read_text())
    del data["backend"]
    workflow.write_text(json.dumps(data))
    _minimal_pack(employee_mods_root, "retired")
    monkeypatch.setattr(duty_roster, "retired_duty_employee_ids", lambda: frozenset({"retired"}))

    healthy_path = "/api/test-employee/healthy/ping"
    broken_path = "/api/test-employee/broken/ping"
    receipt = _reload(reload_client)
    rows = {row["pack_id"]: row for row in receipt["data"]["route_results"]}
    assert receipt["success"] is False
    assert receipt["data"]["routes_reloaded"] == ["healthy"]
    assert rows["healthy"]["paths"] == [healthy_path]
    assert (rows["broken"]["status"], rows["broken"]["paths"]) == ("failed", [])
    assert rows["workflow-only"]["reason"] == "no_backend"
    assert rows["retired"]["reason"] == "retired"
    assert reload_client.get(healthy_path).json()["pack_id"] == "healthy"
    assert reload_client.get(broken_path).status_code == 404
    assert get_mod_manager().get_blueprint_failures()
    assert _reload(reload_client, "broken")["success"] is False
    missing = _reload(reload_client, "missing")
    assert missing["success"] is False
    assert missing["data"]["route_results"][0]["reason"] == "not_installed"

    source.write_text((healthy / "backend/blueprints.py").read_text())
    for _ in range(2):
        receipt = _reload(reload_client, "broken")
        assert receipt["success"] is True
        assert receipt["data"]["routes_reloaded"] == ["broken"]
        assert receipt["data"]["route_results"][0]["paths"] == [broken_path]
        assert reload_client.get(broken_path).json()["pack_id"] == "broken"
    assert [getattr(route, "path", None) for route in reload_client.app.routes].count(
        broken_path
    ) == 1
    assert _reload(reload_client)["success"] is True


@pytest.mark.parametrize(
    "registrar",
    [
        "def broken source",
        "def register_fastapi_routes(app, pid): pass",
        "def register_fastapi_routes(app, pid):\n"
        "    app.add_api_route('/partial', lambda: {})\n"
        "    raise OSError('incomplete')",
    ],
)
def test_empty_or_partial_mount_can_retry(employee_mods_root, reload_client, registrar):
    source = _minimal_pack(employee_mods_root, "repair") / "backend/blueprints.py"
    working = source.read_text()
    source.write_text(registrar)
    assert _reload(reload_client, "repair")["success"] is False
    assert reload_client.get("/partial").status_code == 404
    source.write_text(working)
    assert _reload(reload_client, "repair")["success"] is True
    assert reload_client.get("/api/test-employee/repair/ping").status_code == 200


def test_route_cache_belongs_to_serving_app(employee_mods_root, reload_client):
    from app.infrastructure.mods.mod_manager import get_mod_manager, register_employee_pack_routes

    _minimal_pack(employee_mods_root, "isolated")
    assert register_employee_pack_routes(FastAPI(), get_mod_manager(), "isolated")
    assert _reload(reload_client, "isolated")["success"] is True
    assert reload_client.get("/api/test-employee/isolated/ping").json()["pack_id"] == "isolated"


def test_disabled_and_control_plane_skips(employee_mods_root, reload_client, monkeypatch):
    from app.mod_sdk import duty_roster

    monkeypatch.setattr(duty_roster, "retired_duty_employee_ids", lambda: frozenset())
    _minimal_pack(employee_mods_root, "llm-ops-engineer")
    monkeypatch.setenv("XCAGI_PRODUCT_SKU", "enterprise")
    target = _reload(reload_client, "llm-ops-engineer")
    assert target["data"]["route_results"][0]["reason"] == "product_plane"
    assert target["data"]["routes_reloaded"] == []
    assert reload_client.get("/api/test-employee/llm-ops-engineer/ping").status_code == 404
    monkeypatch.setenv("XCAGI_DISABLE_MODS", "1")
    assert (
        _reload(reload_client, "llm-ops-engineer")["data"]["route_results"][0]["reason"]
        == "disabled"
    )


@pytest.mark.parametrize("subsystem", ["triggers", "tools"])
def test_stage_error_preserves_ready_routes(
    employee_mods_root, reload_client, monkeypatch, subsystem
):
    from app.application.employee_runtime import triggers
    from app.mod_sdk import employee_tool_registry

    def unavailable(*args):
        raise OSError("unavailable")

    _minimal_pack(employee_mods_root, "stage")
    if subsystem == "tools":
        monkeypatch.setattr(employee_tool_registry, "build_employee_tools_status", unavailable)
    else:
        monkeypatch.setattr(triggers, "refresh_employee_triggers", unavailable)
    receipt = _reload(reload_client, "stage")
    assert receipt["success"] is False
    assert receipt["data"]["refresh_errors"] == [subsystem]
    assert receipt["data"]["routes_reloaded"] == ["stage"]
    assert reload_client.get("/api/test-employee/stage/ping").status_code == 200


def test_refresh_without_csrf_does_not_mount(employee_mods_root, reload_client):
    _minimal_pack(employee_mods_root, "protected")
    del reload_client.headers["X-CSRF-Token"]
    response = reload_client.post("/api/mod-store/reload-employees", json={"pack_id": "protected"})
    assert response.status_code == 403
    assert reload_client.get("/api/test-employee/protected/ping").status_code == 404
