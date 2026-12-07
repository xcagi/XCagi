"""Staffing installation, duty operations and gap closure."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from tests.fixtures.xcmax_admin_routes import (
    assert_admin_dispatch,
    assert_admin_list,
    authenticated_admin,
)
from tests.fixtures.xcmax_admin_routes import client as client


class TestOpsStaffingInstallLocalDataConversion:
    """Cover the data conversion branches (model_dump, dict, str)."""

    def test_no_session_returns_403(self, client: TestClient):
        """Gate check: no admin session → 403."""
        with patch(
            "app.fastapi_routes.xcmax_admin._require_market_admin_session",
            return_value=JSONResponse({"success": False}, status_code=403),
        ):
            resp = client.post("/api/xcmax/ops/staffing/install-local", json={"employee_id": "e1"})
        assert resp.status_code == 403

    def test_missing_employee_id_returns_400(self, client: TestClient):
        """Line 1551: missing employee_id → 400."""
        with authenticated_admin():
            resp = client.post("/api/xcmax/ops/staffing/install-local", json={})
        assert resp.status_code == 400

    def test_result_with_model_dump(self, client: TestClient):
        """Line 1557: result has model_dump → use it."""
        result_obj = MagicMock()
        result_obj.model_dump.return_value = {"success": True, "data": "ok"}
        with (
            authenticated_admin(),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(return_value=result_obj),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/install-local", json={"employee_id": "e1"})
        assert resp.status_code == 200
        assert resp.json()["data"]["data"] == "ok"

    def test_result_is_dict(self, client: TestClient):
        """Line 1559: result is dict → use directly."""
        with (
            authenticated_admin(),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(return_value={"success": True, "data": "dict-result"}),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/install-local", json={"employee_id": "e1"})
        assert resp.status_code == 200
        assert resp.json()["data"]["data"] == "dict-result"

    def test_result_is_string(self, client: TestClient):
        """Line 1561: result is neither → str(result)."""
        with (
            authenticated_admin(),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(return_value="string-result"),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/install-local", json={"employee_id": "e1"})
        assert resp.status_code == 200
        assert "string-result" in resp.json()["data"]["result"]

    @pytest.mark.parametrize(
        ("receipt", "installed_id", "expected"),
        [
            ({"success": True}, "e1", True),
            ({"success": True}, "other", False),
            ({"success": False}, "e1", False),
            ({"success": "false"}, "e1", False),
            (None, "e1", False),
        ],
    )
    def test_install_requires_receipt_and_local_pack(
        self, client: TestClient, tmp_path, receipt, installed_id, expected
    ):
        manager = MagicMock(mods_root=str(tmp_path))
        manager.all_mods_roots.return_value = [str(tmp_path)]
        manager.list_loaded_mods.return_value = []

        async def install(pkg_id, version, activate):
            pack_dir = tmp_path / "_employees" / installed_id
            pack_dir.mkdir(parents=True)
            (pack_dir / "manifest.json").write_text(
                json.dumps({"artifact": "employee_pack", "id": installed_id})
            )
            return receipt

        with (
            authenticated_admin(),
            patch("app.infrastructure.mods.mod_manager.get_mod_manager", return_value=manager),
            patch("app.fastapi_routes.mod_store_routes._install_from_catalog", new=install),
        ):
            resp = client.post("/api/xcmax/ops/staffing/install-local", json={"employee_id": "e1"})
        assert resp.status_code == 200
        assert resp.json()["success"] is expected
        assert resp.json()["local_installed"] is (installed_id == "e1")

    def test_recoverable_error_returns_500(self, client: TestClient):
        """Line 1563-1565: error → 500."""
        with (
            authenticated_admin(),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(side_effect=RuntimeError("fail")),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/install-local", json={"employee_id": "e1"})
        assert resp.status_code == 500


class TestOpsStaffingCloseGap:
    """Cover onboard result and install result handling."""

    def test_no_session_returns_403(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._require_market_admin_session",
            return_value=JSONResponse({"success": False}, status_code=403),
        ):
            resp = client.post("/api/xcmax/ops/staffing/close-gap", json={})
        assert resp.status_code == 403

    def test_skip_onboard_and_install(self, client: TestClient):
        """Both skip_onboard and skip_install → no onboard, no install."""
        with (
            authenticated_admin(),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={"remote_verified": True,
                    "missing_remote_employees": ["e1"],
                    "missing_local_employee_packs": ["e2"],
                },
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={}),
            ),
        ):
            resp = client.post(
                "/api/xcmax/ops/staffing/close-gap",
                json={"skip_onboard": True, "skip_install": True},
            )
        assert resp.status_code == 200
        assert resp.json()["success"] is False
        assert resp.json()["data"]["closed"] is False

    def test_onboard_returns_json_response(self, client: TestClient):
        """Line 1590: onboard returns JSONResponse → return it directly."""
        err_resp = JSONResponse({"success": False, "message": "onboard fail"}, status_code=502)
        with (
            authenticated_admin(),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={"remote_verified": True,"missing_remote_employees": ["e1"]},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={}),
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._market_admin_proxy",
                new=AsyncMock(return_value=err_resp),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/close-gap", json={})
        assert resp.status_code == 502

    @pytest.mark.parametrize("installed_ids", [["e1"], ["other"]])
    def test_install_with_model_dump(self, client: TestClient, installed_ids):
        """Line 1601: install result has model_dump."""
        result_obj = MagicMock()
        result_obj.model_dump.return_value = {"success": True, "message": "ok"}
        # build_ops_closure_status is called 3 times: before, mid, after
        # mid needs missing_local_employee_packs for the install loop to execute
        closure_data = [
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": [], "deliverable": True},
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": ["e1"]},
            {
                "remote_verified": True,
                "local_employee_pack_ids": installed_ids,
                "deliverable": "e1" in installed_ids,
            },
        ]
        with (
            authenticated_admin(),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                side_effect=closure_data,
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={}),
            ),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(return_value=result_obj),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/close-gap", json={"skip_onboard": True})
        assert resp.status_code == 200
        result = resp.json()["data"]["install_results"][0]
        assert result["success"] is ("e1" in installed_ids)
        assert result["local_installed"] is ("e1" in installed_ids)

    def test_install_is_dict(self, client: TestClient):
        """Line 1603: install result is dict."""
        closure_data = [
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": [], "deliverable": True},
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": ["e1"]},
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": [], "deliverable": True},
        ]
        with (
            authenticated_admin(),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                side_effect=closure_data,
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={}),
            ),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(return_value={"success": False, "message": "fail"}),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/close-gap", json={"skip_onboard": True})
        assert resp.status_code == 200
        assert resp.json()["data"]["install_results"][0]["success"] is False

    def test_install_is_string(self, client: TestClient):
        """Line 1605: install result is string -> data = {'result': str(result)}.

        success defaults to True, message defaults to ''.
        """
        closure_data = [
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": [], "deliverable": True},
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": ["e1"]},
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": [], "deliverable": True},
        ]
        with (
            authenticated_admin(),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                side_effect=closure_data,
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={}),
            ),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(return_value="string-result"),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/close-gap", json={"skip_onboard": True})
        assert resp.status_code == 200
        install_results = resp.json()["data"]["install_results"]
        assert install_results[0]["success"] is False
        assert install_results[0]["message"] == ""

    def test_install_recoverable_error(self, client: TestClient):
        """Lines 1613-1616: install raises RECOVERABLE_ERRORS."""
        closure_data = [
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": [], "deliverable": True},
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": ["e1"]},
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": [], "deliverable": True},
        ]
        with (
            authenticated_admin(),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                side_effect=closure_data,
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={}),
            ),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(side_effect=OSError("install fail")),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/close-gap", json={"skip_onboard": True})
        assert resp.status_code == 200
        assert resp.json()["data"]["install_results"][0]["success"] is False
        assert (
            resp.json()["data"]["install_results"][0]["message"]
            == "员工配置安装失败，请查看服务日志"
        )
        assert "install fail" not in resp.text

    def test_onboard_dict_result(self, client: TestClient):
        """Lines 1620-1621: onboard_result is dict with success=False."""
        closure_data = [
            {"remote_verified": True,"missing_remote_employees": ["e1"]},
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": [], "deliverable": True},
            {"remote_verified": True,"missing_remote_employees": [], "missing_local_employee_packs": [], "deliverable": True},
        ]
        with (
            authenticated_admin(),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                side_effect=closure_data,
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={}),
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._market_admin_proxy",
                new=AsyncMock(return_value={"success": False, "msg": "fail"}),
            ),
        ):
            resp = client.post("/api/xcmax/ops/staffing/close-gap", json={"skip_install": True})
        assert resp.status_code == 200
        assert resp.json()["data"]["onboard_ok"] is False


class TestOpsEndpoints:
    def test_ops_job_detail_invalid_id(self, client: TestClient):
        """Lines 1488-1489: jid empty → 400."""
        with authenticated_admin():
            resp = client.get("/api/xcmax/ops/jobs/   ")
        # sanitize strips spaces to empty → 400
        assert resp.status_code in (400, 422)

    def test_ops_duty_run_detail_invalid(self, client: TestClient):
        """Lines 1505-1506: run_id <= 0 → 400."""
        with authenticated_admin():
            resp = client.get("/api/xcmax/ops/duty-runs/0")
        assert resp.status_code == 400

    def test_ops_staffing_install_local_missing_id(self, client: TestClient):
        """Lines 1549-1551: no employee_id → 400."""
        with authenticated_admin():
            resp = client.post("/api/xcmax/ops/staffing/install-local", json={})
        assert resp.status_code == 400


class TestOpsRoutesAdditional:
    @pytest.mark.asyncio
    async def test_ops_duty_health_dict(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={"healthy": True, "staffing": {}}),
            ),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={
                    "remote_health": {"healthy": True},
                    "staffing": {"filled": 5},
                    "planned_employee_ids": ["e1"],
                    "registered_employee_ids": ["e1"],
                    "planned_local_installed_count": 1,
                    "extra_local_employee_pack_ids": [],
                },
            ),
        ):
            response = client.get("/api/xcmax/ops/duty-health")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_duty_health_non_dict(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value="not a dict"),
            ),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={
                    "remote_health": {"healthy": False},
                    "staffing": {"filled": 0},
                },
            ),
        ):
            response = client.get("/api/xcmax/ops/duty-health")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_dispatch(self, client: TestClient):
        assert_admin_dispatch(
            client, "/api/xcmax/ops/dispatch", "action", "test"
        )

    @pytest.mark.asyncio
    async def test_ops_jobs_list(self, client: TestClient):
        assert_admin_list(
            client,
            "app.fastapi_routes.xcmax_admin._market_admin_proxy",
            "/api/xcmax/ops/jobs?limit=10",
        )

    @pytest.mark.asyncio
    async def test_ops_job_detail_valid(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._market_admin_proxy",
            new=AsyncMock(return_value={"success": True, "data": {"id": "job1"}}),
        ):
            response = client.get("/api/xcmax/ops/jobs/job-123")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_job_detail_invalid(self, client: TestClient):
        # Use a job_id that sanitizes to empty (only alnum/-/_ are kept) to
        # exercise the 400 "job_id 无效" branch. A trailing slash would be
        # redirected to the list endpoint and return 401 (no auth).
        response = client.get("/api/xcmax/ops/jobs/%21%21%21")
        assert response.status_code in (400, 404, 422)

    @pytest.mark.asyncio
    async def test_ops_duty_runs(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._market_admin_proxy",
            new=AsyncMock(return_value={"success": True}),
        ):
            response = client.post("/api/xcmax/ops/duty-runs", json={"run_id": 1})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_duty_run_detail_valid(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._market_admin_proxy",
            new=AsyncMock(return_value={"success": True, "data": {"id": 1}}),
        ):
            response = client.get("/api/xcmax/ops/duty-runs/1")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_closure_status_no_session(self, client: TestClient):
        with patch(
            "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
            return_value=None,
        ):
            response = client.get("/api/xcmax/ops/closure-status")
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_ops_closure_status_with_session(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={"healthy": True}),
            ),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={"staffing": {"filled": 5}},
            ),
        ):
            response = client.get("/api/xcmax/ops/closure-status")
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_staffing_onboard_list_ids(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._market_admin_proxy",
            new=AsyncMock(return_value={"success": True}),
        ):
            response = client.post(
                "/api/xcmax/ops/staffing/onboard",
                json={"employee_ids": ["e1", "e2"], "dry_run": True},
            )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_staffing_onboard_string_ids(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._market_admin_proxy",
            new=AsyncMock(return_value={"success": True}),
        ):
            response = client.post(
                "/api/xcmax/ops/staffing/onboard",
                json={"pkg_ids": "e1,e2", "force": True},
            )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_staffing_install_local_no_session(self, client: TestClient):
        with patch(
            "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
            return_value=None,
        ):
            response = client.post(
                "/api/xcmax/ops/staffing/install-local",
                json={"employee_id": "e1"},
            )
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_ops_staffing_install_local_missing_id(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
        ):
            response = client.post(
                "/api/xcmax/ops/staffing/install-local",
                json={"employee_id": ""},
            )
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_ops_staffing_install_local_success(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(return_value={"success": True, "message": "ok"}),
            ),
        ):
            response = client.post(
                "/api/xcmax/ops/staffing/install-local",
                json={"employee_id": "e1"},
            )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_staffing_install_local_pydantic_model(self, client: TestClient):
        mock_model = MagicMock()
        mock_model.model_dump.return_value = {"success": True, "data": {"id": "e1"}}
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(return_value=mock_model),
            ),
        ):
            response = client.post(
                "/api/xcmax/ops/staffing/install-local",
                json={"employee_id": "e1"},
            )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_staffing_install_local_error(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(side_effect=RuntimeError("install fail")),
            ),
            patch(
                "app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS",
                (RuntimeError,),
            ),
        ):
            response = client.post(
                "/api/xcmax/ops/staffing/install-local",
                json={"employee_id": "e1"},
            )
        assert response.status_code == 500

    @pytest.mark.asyncio
    async def test_ops_staffing_close_gap_no_session(self, client: TestClient):
        with patch(
            "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
            return_value=None,
        ):
            response = client.post("/api/xcmax/ops/staffing/close-gap", json={})
        assert response.status_code == 401

    @pytest.mark.asyncio
    async def test_ops_staffing_close_gap_no_missing(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={"healthy": True}),
            ),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={"remote_verified": True,
                    "missing_remote_employees": [],
                    "missing_local_employee_packs": [], "deliverable": True,
                },
            ),
        ):
            response = client.post("/api/xcmax/ops/staffing/close-gap", json={})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_staffing_close_gap_with_onboard(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={"healthy": True}),
            ),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={"remote_verified": True,
                    "missing_remote_employees": ["e1"],
                    "missing_local_employee_packs": [],
                },
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._market_admin_proxy",
                new=AsyncMock(return_value={"success": True}),
            ),
        ):
            response = client.post("/api/xcmax/ops/staffing/close-gap", json={})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_staffing_close_gap_with_install(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={"healthy": True}),
            ),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={"remote_verified": True,
                    "missing_remote_employees": [],
                    "missing_local_employee_packs": ["e1"],
                },
            ),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(return_value={"success": True, "message": "ok"}),
            ),
        ):
            response = client.post("/api/xcmax/ops/staffing/close-gap", json={})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_staffing_close_gap_install_error(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={"healthy": True}),
            ),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={"remote_verified": True,
                    "missing_remote_employees": [],
                    "missing_local_employee_packs": ["e1"],
                },
            ),
            patch(
                "app.fastapi_routes.mod_store_routes._install_from_catalog",
                new=AsyncMock(side_effect=RuntimeError("install fail")),
            ),
            patch(
                "app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS",
                (RuntimeError,),
            ),
        ):
            response = client.post("/api/xcmax/ops/staffing/close-gap", json={})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_ops_staffing_close_gap_skip_onboard(self, client: TestClient):
        with (
            patch(
                "app.fastapi_routes.domains.misc.helpers._session_id_from_request",
                return_value="sid123",
            ),
            patch(
                "app.application.session_account_meta.load_session_account_meta",
                return_value={"account_kind": "admin", "market_is_admin": True},
            ),
            patch(
                "app.fastapi_routes.xcmax_admin._remote_duty_health",
                new=AsyncMock(return_value={"healthy": True}),
            ),
            patch(
                "app.application.ops_closure_status.build_ops_closure_status",
                return_value={"remote_verified": True,
                    "missing_remote_employees": ["e1"],
                    "missing_local_employee_packs": [],
                },
            ),
        ):
            response = client.post(
                "/api/xcmax/ops/staffing/close-gap",
                json={"skip_onboard": True, "skip_install": True},
            )
        assert response.status_code == 200


class TestOpsDutyRunDetailDeep:
    """Cover ops_duty_run_detail invalid run_id."""

    @pytest.mark.asyncio
    async def test_invalid_run_id_returns_400(self, client: TestClient):
        response = client.get("/api/xcmax/ops/duty-runs/0")
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_negative_run_id_returns_400(self, client: TestClient):
        response = client.get("/api/xcmax/ops/duty-runs/-1")
        assert response.status_code in (400, 404, 422)


class TestOpsStaffingOnboardDeep:
    """Cover ops_staffing_onboard with no ids."""

    @pytest.mark.asyncio
    async def test_no_ids(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._market_admin_proxy",
            new=AsyncMock(return_value={"success": True}),
        ) as mock_proxy:
            response = client.post(
                "/api/xcmax/ops/staffing/onboard",
                json={"dry_run": True},
            )
        assert response.status_code == 200
        # Verify payload doesn't have pkg_ids
        args, kwargs = mock_proxy.call_args
        payload = kwargs.get("json_body", {})
        assert "pkg_ids" not in payload

    @pytest.mark.asyncio
    async def test_empty_string_ids(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._market_admin_proxy",
            new=AsyncMock(return_value={"success": True}),
        ) as mock_proxy:
            response = client.post(
                "/api/xcmax/ops/staffing/onboard",
                json={"pkg_ids": "  "},  # Whitespace only
            )
        assert response.status_code == 200
        args, kwargs = mock_proxy.call_args
        payload = kwargs.get("json_body", {})
        assert "pkg_ids" not in payload

    @pytest.mark.asyncio
    async def test_empty_list_ids(self, client: TestClient):
        with patch(
            "app.fastapi_routes.xcmax_admin._market_admin_proxy",
            new=AsyncMock(return_value={"success": True}),
        ) as mock_proxy:
            response = client.post(
                "/api/xcmax/ops/staffing/onboard",
                json={"employee_ids": []},  # Empty list
            )
        assert response.status_code == 200
        args, kwargs = mock_proxy.call_args
        payload = kwargs.get("json_body", {})
        # Empty list should result in empty string for pkg_ids
        if "pkg_ids" in payload:
            assert payload["pkg_ids"] == ""
