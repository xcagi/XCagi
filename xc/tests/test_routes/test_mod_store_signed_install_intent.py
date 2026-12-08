"""Follow install-only intent from the real HTTP routes into signed package receipts (#1530)."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.infrastructure.mods.install_receipts import read_verified_install
from tests.fixtures.mod_store_routes import load_store_routes, store_client
from tests.test_infrastructure.test_mod_manager_ext2 import _signed_manager_fixture


@pytest.mark.parametrize("endpoint", ["upload", "install"])
def test_signed_http_install_only_keeps_runtime_unloaded(tmp_path, monkeypatch, endpoint):
    routes = load_store_routes(market_session=True)
    manager, make_package, _ = _signed_manager_fixture(tmp_path, monkeypatch)
    package = Path(make_package())
    monkeypatch.setattr(routes, "_mod_manager", lambda: manager)
    load = Mock(side_effect=AssertionError("install-only must never load the module"))
    monkeypatch.setattr(manager, "load_mod", load)
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.session_id_from_request",
        lambda request: "test-session",
    )
    user = SimpleNamespace(id=7)
    monkeypatch.setattr(
        "app.infrastructure.auth.dependencies.get_logged_in_user", lambda request: user
    )
    owner = ["tenant:7"]
    monkeypatch.setattr(
        "app.application.tenant_workspace_prefs.resolve_workspace_owner_id",
        lambda request, user: owner[0],
    )

    async def download(path, target, *, headers=None):
        assert path == "/packages/fixture-mod/2.0.0/download"
        target.write_bytes(package.read_bytes())

    monkeypatch.setattr(routes, "catalog_download_to", download)
    with store_client() as client:
        files = {"file": ("fixture.zip", package.read_bytes(), "application/zip")}
        if endpoint == "upload":
            response = client.post("/upload", files=files, data={"activate": "false"})
        else:
            response = client.post(
                "/install", json={"pkg_id": "fixture-mod", "version": "2.0.0", "activate": False}
            )
        assert response.status_code == 200, response.text
        assert response.json()["success"], response.text
        receipt = read_verified_install("fixture-mod", mods_root=manager.mods_root)
        assert receipt["signature_verified"] is True
        assert receipt["runtime_status"] == "installed"
        assert receipt["owner_scope"] == (owner[0] if endpoint == "upload" else "")
        assert Path(receipt["installed_root"], "logic.py").read_text() == "new"
        assert "fixture-mod" not in [mod.id for mod in manager.list_loaded_mods()]
        if endpoint == "upload":
            owner[0] = "tenant:8"
            second = client.post("/upload", files=files, data={"activate": "false"})
            assert second.status_code == 200 and not second.json()["success"]
            assert read_verified_install("fixture-mod", mods_root=manager.mods_root) == receipt
    load.assert_not_called()
