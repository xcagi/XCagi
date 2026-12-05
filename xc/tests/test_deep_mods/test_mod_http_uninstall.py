"""Signed package replacement through upload, FastAPI registration and owner-scoped uninstall."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi import APIRouter

from app.infrastructure.mods.mod_manager import _register_single_mod_http_routes
from tests.test_deep_mods.test_mod_uninstall_authorization import (
    _authenticated,
)
from tests.test_deep_mods.test_mod_uninstall_authorization import (
    uninstall_client as uninstall_client,
)
from tests.test_deep_mods.test_mod_uninstall_authorization import (
    upload_manager as upload_manager,
)


def test_uninstall_restores_host_alias_and_reinstall_runs_new_code(
    tmp_path, signed_runtime_mod, upload_manager, uninstall_client
):
    mid = "mod-http-lifecycle"
    app = uninstall_client.app
    base = f"/api/mod/{mid}"
    host = APIRouter()

    @host.get("/version")
    def version_host_alias():
        return "host"

    @host.get("/menu")
    def menu():
        return "host-menu"

    app.include_router(host, prefix=base)
    for index, version in enumerate(("1.0.0", "2.0.0"), 1):
        source = tmp_path / f"source-{version}"
        backend = source / "backend"
        backend.mkdir(parents=True)
        manifest = {
            "id": mid,
            "name": "Route fixture",
            "version": version,
            "scope": "account",
            "backend": {"entry": "api"},
        }
        (source / "manifest.json").write_text(json.dumps(manifest))
        (backend / "api.py").write_text(
            "from fastapi import APIRouter\n"
            "from mod_http_fixture_helper import answer\n"
            "def register_fastapi_routes(app, mid):\n"
            "    router = APIRouter()\n"
            "    router.get('/mod-version')(answer)\n"
            "    router.get('/version')(answer)\n"
            "    app.include_router(router, prefix='/api/mod/' + mid)\n"
        )
        (backend / "mod_http_fixture_helper.py").write_text(f"def answer(): return {version!r}\n")
        package, _, _ = signed_runtime_mod.build_package(mod_id=mid, version=version, source=source)
        headers = _authenticated(uninstall_client, f"mod-session-{index}")
        with Path(package).open("rb") as stream:
            response = uninstall_client.post(
                "/api/mod-store/upload",
                headers=headers,
                params={"activate": "true"},
                files={"file": ("fixture.zip", stream, "application/zip")},
            )
        assert response.status_code == 200 and response.json()["success"] is True, response.text
        assert _register_single_mod_http_routes(app, upload_manager, mid)
        assert uninstall_client.get(base + "/version").json() == version
        assert uninstall_client.get(base + "/mod-version").json() == version
        assert uninstall_client.get(base + "/menu").json() == "host-menu"
        assert base + "/mod-version" in app.openapi()["paths"]
        result = uninstall_client.post(
            "/api/mod-store/uninstall", json={"mod_id": mid}, headers=headers
        )
        assert result.status_code == 200 and result.json()["success"] is True
        assert uninstall_client.get(base + "/mod-version").status_code == 404
        assert uninstall_client.get(base + "/version").json() == "host"
        assert uninstall_client.get(base + "/menu").json() == "host-menu"
        assert base + "/mod-version" not in app.openapi()["paths"]


def test_failed_mount_and_overlapping_mods_preserve_other_app_routes(upload_manager, tmp_path):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.infrastructure.mods.manifest import ModMetadata
    from app.infrastructure.mods.mod_manager import get_mod_registry

    app = FastAPI()
    client = TestClient(app)
    parent = APIRouter()

    @parent.get("/shared")
    def shared_host_alias():
        return "host"

    app.include_router(parent)
    second_app = FastAPI()
    second_app.include_router(parent)
    second_client = TestClient(second_app)

    def register(mod_id):
        def routes(target_app, installed_id):
            def shared():
                return installed_id

            target_app.add_api_route("/shared", shared)
            target_app.add_api_route("/" + installed_id, shared)

        metadata = ModMetadata(
            id=mod_id,
            version="1.0.0",
            name=mod_id,
            backend_entry="api",
            mod_path=str(tmp_path / mod_id),
        )
        get_mod_registry().register_mod(metadata)
        module = SimpleNamespace(register_fastapi_routes=routes)
        upload_manager._backend_entry_modules[mod_id] = module
        return module

    first = register("first")
    register("second")

    # The HTTP route has already been installed and replaced its host alias when
    # the companion WebSocket registrar fails. Retrying must start from a clean app.
    def interrupted(_):
        raise OSError("interrupted registration")

    first.register_websocket_routes = interrupted
    assert not _register_single_mod_http_routes(app, upload_manager, "first")
    assert client.get("/first").status_code == 404
    assert client.get("/shared").json() == "host"
    del first.register_websocket_routes
    assert _register_single_mod_http_routes(app, upload_manager, "first")
    assert _register_single_mod_http_routes(second_app, upload_manager, "first")
    assert _register_single_mod_http_routes(app, upload_manager, "second")
    assert client.get("/shared").json() == second_client.get("/shared").json() == "first"

    assert upload_manager.unload_mod("first")
    assert client.get("/first").status_code == second_client.get("/first").status_code == 404
    assert client.get("/shared").json() == client.get("/second").json() == "second"
    assert second_client.get("/shared").json() == "host"
    assert upload_manager.unload_mod("second")
    assert client.get("/shared").json() == "host"
