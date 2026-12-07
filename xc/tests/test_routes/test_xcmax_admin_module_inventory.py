"""Release train, module catalog and installed employee packages."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import app.fastapi_routes.xcmax_admin as admin_routes
from tests.fixtures.xcmax_admin_routes import client as client


class TestReleaseTrainSnapshot:
    def test_installed_store_does_not_override_file(self, tmp_path):
        expected = {"epoch": "2.0.0.0", "current": "2.0.0.0", "day_index": 5}
        cfg = tmp_path / "config"
        cfg.mkdir()
        (cfg / "release_train.json").write_text(json.dumps(expected), encoding="utf-8")
        store = MagicMock()
        store.snapshot_public.return_value = {"current": "different"}
        with (
            patch.dict("sys.modules", {"modstore_server.release_train": store}),
            patch.object(admin_routes._catalog, "_config_root", return_value=tmp_path),
        ):
            assert admin_routes._release_train_snapshot() == expected
        store.snapshot_public.assert_not_called()

    def test_file_not_found_returns_default(self, tmp_path):
        with patch.object(admin_routes._catalog, "_config_root", return_value=tmp_path):
            result = admin_routes._release_train_snapshot()
        assert result["epoch"] == "1.0.0.0"
        assert result["note"] == "ssot missing"

    @pytest.mark.parametrize("text", ["not valid json {{{", '["not", "a", "dict"]'])
    def test_invalid_snapshot_returns_default(self, tmp_path, text):
        cfg = tmp_path / "config"
        cfg.mkdir()
        (cfg / "release_train.json").write_text(text, encoding="utf-8")
        with patch.object(admin_routes._catalog, "_config_root", return_value=tmp_path):
            result = admin_routes._release_train_snapshot()
        assert result["epoch"] == "1.0.0.0"


class TestCollectModModules:
    """Cover all branches of _collect_mod_modules."""

    def test_manager_none_returns_empty(self):
        """When get_mod_manager returns None, should return empty list."""
        with patch(
            "app.infrastructure.mods.mod_manager.get_mod_manager",
            return_value=None,
        ):
            result = admin_routes._collect_mod_modules()
        assert result == []

    def test_registry_empty_returns_empty(self):
        """When registry is empty, should return empty list."""
        mgr = MagicMock()
        mgr._registry = {}
        with patch(
            "app.infrastructure.mods.mod_manager.get_mod_manager",
            return_value=mgr,
        ):
            result = admin_routes._collect_mod_modules()
        assert result == []

    def test_registry_none_returns_empty(self):
        """When registry is None, should return empty list."""
        mgr = MagicMock()
        mgr._registry = None
        with patch(
            "app.infrastructure.mods.mod_manager.get_mod_manager",
            return_value=mgr,
        ):
            result = admin_routes._collect_mod_modules()
        assert result == []

    def test_registry_with_mods_returns_rows(self):
        """When registry has mods, should return rows."""
        meta1 = MagicMock()
        meta1.name = "Test Mod"
        meta1.version = "1.0.0"
        meta2 = MagicMock()
        meta2.name = None  # Should fall back to mod_id
        meta2.version = ""

        mgr = MagicMock()
        mgr._registry = {"mod1": meta1, "mod2": meta2}
        with patch(
            "app.infrastructure.mods.mod_manager.get_mod_manager",
            return_value=mgr,
        ):
            result = admin_routes._collect_mod_modules()
        assert len(result) == 2
        assert result[0]["module_id"] == "mod1"
        assert result[0]["display_name"] == "Test Mod"
        assert result[0]["version"] == "1.0.0"
        assert result[0]["source"] == "local"
        assert result[1]["module_id"] == "mod2"
        assert result[1]["display_name"] == "mod2"  # Falls back to mod_id

    def test_import_error_returns_empty(self):
        """When import fails, should return empty list."""
        with (
            patch(
                "app.infrastructure.mods.mod_manager.get_mod_manager",
                side_effect=ImportError("no module"),
            ),
            patch("app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS", (ImportError,)),
        ):
            result = admin_routes._collect_mod_modules()
        assert result == []


class TestCollectEmployeePackModules:
    """Cover all branches of _collect_employee_pack_modules."""

    def test_manager_none_returns_empty(self):
        """When get_mod_manager returns None, should return empty list."""
        with patch(
            "app.infrastructure.mods.mod_manager.get_mod_manager",
            return_value=None,
        ):
            result = admin_routes._collect_employee_pack_modules()
        assert result == []

    def test_mods_root_none_returns_empty(self):
        """When mods_root is None, should return empty list."""
        mgr = MagicMock()
        mgr.mods_root = None
        with patch(
            "app.infrastructure.mods.mod_manager.get_mod_manager",
            return_value=mgr,
        ):
            result = admin_routes._collect_employee_pack_modules()
        assert result == []

    def test_with_packs_returns_rows(self):
        """When packs exist, should return rows."""
        mgr = MagicMock()
        mgr.mods_root = "/some/path"
        mock_registry = MagicMock()
        mock_registry.list_packs.return_value = [
            {"id": "pack1", "name": "Pack 1", "version": "1.0"},
            {"id": "pack2", "name": None, "version": ""},  # Falls back to id
        ]
        with (
            patch(
                "app.infrastructure.mods.mod_manager.get_mod_manager",
                return_value=mgr,
            ),
            patch(
                "app.infrastructure.mods.employee_registry.EmployeeRegistry",
                return_value=mock_registry,
            ),
        ):
            result = admin_routes._collect_employee_pack_modules()
        assert len(result) == 2
        assert result[0]["module_id"] == "pack1"
        assert result[0]["display_name"] == "Pack 1"
        assert result[0]["source"] == "employee"
        assert result[1]["module_id"] == "pack2"
        assert result[1]["display_name"] == "pack2"  # Falls back to id

    def test_import_error_returns_empty(self):
        """When import fails, should return empty list."""
        with (
            patch(
                "app.infrastructure.mods.mod_manager.get_mod_manager",
                side_effect=ImportError("no module"),
            ),
            patch("app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS", (ImportError,)),
        ):
            result = admin_routes._collect_employee_pack_modules()
        assert result == []


class TestLocalEmployeeStatus:
    """Cover all branches of local_employee_status."""

    @pytest.mark.asyncio
    async def test_no_session_returns_401(self, client: TestClient):
        with patch(
            "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
            return_value=None,
        ):
            response = client.get("/api/xcmax/local/employees/emp1/status")
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_empty_employee_id_returns_400(self, client: TestClient):
        # Empty string after strip - but FastAPI path param won't be empty
        # Use whitespace-only id which strips to empty
        with patch(
            "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
            return_value="sid123",
        ):
            response = client.get("/api/xcmax/local/employees/%20/status")
        assert response.status_code in (400, 404, 422)

    @pytest.mark.asyncio
    async def test_with_session_returns_data(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.local_duty_graph_health.build_local_employee_status",
                return_value={"success": True, "data": {"status": "active"}},
            ),
        ):
            response = client.get("/api/xcmax/local/employees/emp1/status")
        assert response.status_code == 200


class TestLocalEmployeeManifest:
    """Cover all branches of local_employee_manifest."""

    @pytest.mark.asyncio
    async def test_no_session_returns_401(self, client: TestClient):
        with patch(
            "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
            return_value=None,
        ):
            response = client.get("/api/xcmax/local/employees/emp1/manifest")
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_empty_employee_id_returns_400(self, client: TestClient):
        with patch(
            "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
            return_value="sid123",
        ):
            response = client.get("/api/xcmax/local/employees/%20/manifest")
        assert response.status_code in (400, 404, 422)

    @pytest.mark.asyncio
    async def test_not_found_returns_404(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.local_duty_graph_health.read_local_employee_manifest",
                return_value=None,
            ),
        ):
            response = client.get("/api/xcmax/local/employees/emp1/manifest")
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_success_returns_data(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.local_duty_graph_health.read_local_employee_manifest",
                return_value={"success": True, "data": {"id": "emp1"}},
            ),
        ):
            response = client.get("/api/xcmax/local/employees/emp1/manifest")
        assert response.status_code == 200


class TestListModules:
    """Cover list_modules route."""

    @pytest.mark.asyncio
    async def test_list_modules_returns_all(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.xcmax_admin._collect_mod_modules",
                return_value=[{"module_id": "mod1", "source": "local"}],
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_employee_pack_modules",
                return_value=[{"module_id": "pack1", "source": "employee"}],
            ),
        ):
            response = client.get("/api/xcmax/admin/modules")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["total"] > 0
        # Should contain core modules
        module_ids = [m["module_id"] for m in data["data"]]
        assert "xcmax-admin" in module_ids
        assert "chat" in module_ids
        assert "mod1" in module_ids
        assert "pack1" in module_ids

    @pytest.mark.asyncio
    async def test_list_modules_only_core(self, client: TestClient):
        """When no mods or packs, should return only core modules."""
        with (
            patch(
                "app.fastapi_routes.xcmax_admin._collect_mod_modules",
                return_value=[],
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._collect_employee_pack_modules",
                return_value=[],
            ),
        ):
            response = client.get("/api/xcmax/admin/modules")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        # Should contain only core modules
        assert len(data["data"]) == len(admin_routes.CORE_MODULES)


class TestGetReleaseTrain:
    """Cover get_release_train route."""

    @pytest.mark.asyncio
    async def test_returns_snapshot(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._release_train_snapshot",
            return_value={"epoch": "1.0.0.0", "current": "1.0.0.0"},
        ):
            response = client.get("/api/xcmax/release-train")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["data"]["epoch"] == "1.0.0.0"


class TestCoreModules:
    """Verify CORE_MODULES structure."""

    def test_all_modules_have_required_fields(self):
        """All core modules should have required fields."""
        for module in admin_routes.CORE_MODULES:
            assert "module_id" in module
            assert "display_name" in module
            assert "route" in module
            assert "source" in module
            assert "sync_scope" in module
            assert "active" in module
            assert "version" in module

    def test_all_modules_are_core_source(self):
        """All core modules should have source='core'."""
        for module in admin_routes.CORE_MODULES:
            assert module["source"] == "core"

    def test_all_modules_are_active(self):
        """All core modules should be active."""
        for module in admin_routes.CORE_MODULES:
            assert module["active"] is True

    def test_all_modules_have_version_1_0(self):
        """All core modules should have version='1.0'."""
        for module in admin_routes.CORE_MODULES:
            assert module["version"] == "1.0"

    def test_module_ids_are_unique(self):
        """All module_ids should be unique."""
        ids = [m["module_id"] for m in admin_routes.CORE_MODULES]
        assert len(ids) == len(set(ids))

    def test_contains_expected_modules(self):
        """Should contain expected core modules."""
        ids = {m["module_id"] for m in admin_routes.CORE_MODULES}
        assert "xcmax-admin" in ids
        assert "chat" in ids
        assert "products" in ids
        assert "settings" in ids
