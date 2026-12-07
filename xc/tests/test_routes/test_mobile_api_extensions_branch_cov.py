"""Management roster, employee manifests and administrative capabilities."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tests.fixtures.mobile_routes import (
    mobile_api as mobile_api,
)
from tests.fixtures.mobile_routes import (
    mobile_user,
)
from tests.fixtures.mobile_routes import (
    offline_circle_reports as offline_circle_reports,
)


class TestAdminRosterIdsByDepartmentOrder:
    def test_recoverable_error_returns_empty(self, mobile_api):
        """branch: RECOVERABLE_ERRORS → []."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            side_effect=ValueError("boom"),
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == []

    def test_empty_admin_dict(self, mobile_api):
        """branch: admin dict has no departments or planned_employee_ids."""
        with patch("app.mod_sdk.employee_ssot.derive_admin_duty_roster", return_value={}):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == []

    def test_departments_not_list(self, mobile_api):
        """branch: departments is not a list."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={"departments": "not-a-list"},
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == []

    def test_department_not_dict_skipped(self, mobile_api):
        """branch: department is not a dict → skip."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={"departments": ["not-a-dict"]},
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == []

    def test_employees_not_list_skipped(self, mobile_api):
        """branch: department.employees is not a list → skip."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={"departments": [{"employees": "not-a-list"}]},
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == []

    def test_employee_not_dict_skipped(self, mobile_api):
        """branch: employee is not a dict → skip."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={"departments": [{"employees": ["not-a-dict"]}]},
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == []

    def test_employee_empty_id_skipped(self, mobile_api):
        """branch: employee.id is empty → skip."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={"departments": [{"employees": [{"id": ""}]}]},
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == []

    def test_valid_employees_collected(self, mobile_api):
        """branch: valid employees collected in order."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={
                "departments": [
                    {"employees": [{"id": "e1"}, {"id": "e2"}]},
                    {"employees": [{"id": "e3"}]},
                ]
            },
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == ["e1", "e2", "e3"]

    def test_duplicate_ids_deduplicated(self, mobile_api):
        """branch: duplicate ids are deduplicated."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={
                "departments": [
                    {"employees": [{"id": "e1"}, {"id": "e2"}]},
                    {"employees": [{"id": "e1"}]},
                ]
            },
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == ["e1", "e2"]

    def test_planned_employee_ids_appended(self, mobile_api):
        """branch: planned_employee_ids appended after department employees."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={
                "departments": [{"employees": [{"id": "e1"}]}],
                "planned_employee_ids": ["e2", "e3"],
            },
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == ["e1", "e2", "e3"]

    def test_planned_employee_ids_with_none(self, mobile_api):
        """branch: planned_employee_ids with None values → skipped."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={"planned_employee_ids": [None, "e1", ""]},
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == ["e1"]

    def test_planned_employee_ids_dedup_against_departments(self, mobile_api):
        """branch: planned_employee_ids deduped against department ids."""
        with patch(
            "app.mod_sdk.employee_ssot.derive_admin_duty_roster",
            return_value={
                "departments": [{"employees": [{"id": "e1"}]}],
                "planned_employee_ids": ["e1", "e2"],
            },
        ):
            result = mobile_api._admin_roster_ids_by_department_order()
        assert result == ["e1", "e2"]


class TestAdminRosterAreaLabels:
    def test_recoverable_error_returns_empty(self, mobile_api):
        """branch: RECOVERABLE_ERRORS → {}."""
        with patch(
            "app.mod_sdk.duty_roster.load_duty_roster_document",
            side_effect=ValueError("boom"),
        ):
            result = mobile_api._admin_roster_area_labels()
        assert result == {}

    def test_doc_not_dict_returns_empty(self, mobile_api):
        """branch: doc is not a dict → {}."""
        with patch("app.mod_sdk.duty_roster.load_duty_roster_document", return_value="not-a-dict"):
            result = mobile_api._admin_roster_area_labels()
        assert result == {}

    def test_areas_not_dict_returns_empty(self, mobile_api):
        """branch: areas is not a dict → {}."""
        with patch(
            "app.mod_sdk.duty_roster.load_duty_roster_document",
            return_value={"areas": "not-a-dict"},
        ):
            result = mobile_api._admin_roster_area_labels()
        assert result == {}

    def test_area_not_dict_skipped(self, mobile_api):
        """branch: area is not a dict → skip."""
        with patch(
            "app.mod_sdk.duty_roster.load_duty_roster_document",
            return_value={"areas": {"a1": "not-a-dict"}},
        ):
            result = mobile_api._admin_roster_area_labels()
        assert result == {}

    def test_area_with_valid_label_and_ids(self, mobile_api):
        """branch: area has label and ids → mapped."""
        with patch(
            "app.mod_sdk.duty_roster.load_duty_roster_document",
            return_value={
                "areas": {
                    "a1": {"label": "Sales", "ids": ["e1", "e2"]},
                }
            },
        ):
            result = mobile_api._admin_roster_area_labels()
        assert result == {"e1": "Sales", "e2": "Sales"}

    def test_area_with_empty_label_skipped(self, mobile_api):
        """branch: area has empty label → skip."""
        with patch(
            "app.mod_sdk.duty_roster.load_duty_roster_document",
            return_value={"areas": {"a1": {"label": "", "ids": ["e1"]}}},
        ):
            result = mobile_api._admin_roster_area_labels()
        assert result == {}

    def test_area_with_empty_id_skipped(self, mobile_api):
        """branch: area has empty id → skip."""
        with patch(
            "app.mod_sdk.duty_roster.load_duty_roster_document",
            return_value={"areas": {"a1": {"label": "Sales", "ids": ["", "e1"]}}},
        ):
            result = mobile_api._admin_roster_area_labels()
        assert result == {"e1": "Sales"}

    def test_area_ids_not_list(self, mobile_api):
        """branch: area.ids is not a list → skip (None iteration)."""
        with patch(
            "app.mod_sdk.duty_roster.load_duty_roster_document",
            return_value={"areas": {"a1": {"label": "Sales", "ids": None}}},
        ):
            result = mobile_api._admin_roster_area_labels()
        assert result == {}

    def test_first_label_wins_for_duplicate_id(self, mobile_api):
        """branch: duplicate id → first label wins."""
        with patch(
            "app.mod_sdk.duty_roster.load_duty_roster_document",
            return_value={
                "areas": {
                    "a1": {"label": "First", "ids": ["e1"]},
                    "a2": {"label": "Second", "ids": ["e1"]},
                }
            },
        ):
            result = mobile_api._admin_roster_area_labels()
        assert result == {"e1": "First"}


class TestAdminEmployeeManifest:
    def test_empty_employee_id_returns_empty(self, mobile_api):
        """branch: employee_id is empty → {}."""
        assert mobile_api._admin_employee_manifest("") == {}

    def test_none_employee_id_returns_empty(self, mobile_api):
        """branch: employee_id is None → {}."""
        assert mobile_api._admin_employee_manifest(None) == {}

    def test_file_not_found_returns_empty(self, mobile_api):
        """branch: file doesn't exist → {}."""
        with patch("pathlib.Path.read_text", side_effect=OSError("not found")):
            assert mobile_api._admin_employee_manifest("emp1") == {}

    def test_invalid_json_returns_empty(self, mobile_api):
        """branch: file has invalid JSON → {}."""
        with patch("pathlib.Path.read_text", return_value="not json"):
            assert mobile_api._admin_employee_manifest("emp1") == {}

    def test_valid_json_not_dict_returns_empty(self, mobile_api):
        """branch: file has valid JSON but not a dict → {}."""
        with patch("pathlib.Path.read_text", return_value='["not", "a", "dict"]'):
            assert mobile_api._admin_employee_manifest("emp1") == {}

    def test_valid_json_dict_returned(self, mobile_api):
        """branch: file has valid JSON dict → returned."""
        with patch("pathlib.Path.read_text", return_value='{"name": "Alice"}'):
            result = mobile_api._admin_employee_manifest("emp1")
        assert result == {"name": "Alice"}


class TestAdminDutyRecordsFromRoster:
    def test_empty_roster_ids_returns_registry(self, mobile_api):
        """branch: roster_ids empty → return registry as-is."""
        registry = [{"id": "e1", "name": "Alice"}]
        with (
            patch.object(mobile_api, "_load_admin_duty_records", return_value=registry),
            patch.object(mobile_api, "_admin_roster_ids_by_department_order", return_value=[]),
        ):
            result = mobile_api._admin_duty_records_from_roster()
        assert result == registry

    def test_no_intersection_returns_registry(self, mobile_api):
        """branch: registry_ids and roster_id_set have no intersection → return registry."""
        registry = [{"id": "e1", "name": "Alice"}]
        with (
            patch.object(mobile_api, "_load_admin_duty_records", return_value=registry),
            patch.object(mobile_api, "_admin_roster_ids_by_department_order", return_value=["e2"]),
            patch.object(mobile_api, "_admin_roster_area_labels", return_value={}),
            patch.object(mobile_api, "_admin_employee_manifest", return_value={}),
        ):
            result = mobile_api._admin_duty_records_from_roster()
        assert result == registry

    def test_intersection_builds_records(self, mobile_api):
        """branch: intersection exists → build records from roster."""
        registry = [{"id": "e1", "name": "Alice", "description": "desc"}]
        with (
            patch.object(mobile_api, "_load_admin_duty_records", return_value=registry),
            patch.object(mobile_api, "_admin_roster_ids_by_department_order", return_value=["e1"]),
            patch.object(mobile_api, "_admin_roster_area_labels", return_value={"e1": "Sales"}),
            patch.object(
                mobile_api,
                "_admin_employee_manifest",
                return_value={"name": "Alice", "employee": {"label": "Alice"}},
            ),
        ):
            result = mobile_api._admin_duty_records_from_roster()
        assert len(result) == 1
        assert result[0]["id"] == "e1"
        assert result[0]["yuangon_area"] == "Sales"
        assert result[0]["is_duty_employee"] is True

    def test_record_with_no_id_in_registry_uses_eid(self, mobile_api):
        """branch: registry entry has no id → uses roster eid via setdefault."""
        registry = [{"name": "Unknown"}]
        with (
            patch.object(mobile_api, "_load_admin_duty_records", return_value=registry),
            patch.object(mobile_api, "_admin_roster_ids_by_department_order", return_value=["e1"]),
            patch.object(mobile_api, "_admin_roster_area_labels", return_value={}),
            patch.object(mobile_api, "_admin_employee_manifest", return_value={}),
        ):
            result = mobile_api._admin_duty_records_from_roster()
        assert len(result) == 1
        assert result[0]["id"] == "e1"

    def test_manifest_employee_not_dict(self, mobile_api):
        """branch: manifest.employee is not a dict → employee_meta is {}."""
        with (
            patch.object(mobile_api, "_load_admin_duty_records", return_value=[]),
            patch.object(mobile_api, "_admin_roster_ids_by_department_order", return_value=["e1"]),
            patch.object(mobile_api, "_admin_roster_area_labels", return_value={}),
            patch.object(mobile_api, "_admin_employee_manifest", return_value={"employee": "not-a-dict"}),
        ):
            result = mobile_api._admin_duty_records_from_roster()
        assert len(result) == 1
        assert result[0]["name"] == "e1"  # falls back to eid


class TestMobileEmployeeSsot:
    @pytest.mark.asyncio
    async def test_user_none_returns_401(self, mobile_api):
        from fastapi import Request, Response

        result = await mobile_api.mobile_employee_ssot(
            Request({"type": "http", "headers": []}), Response(), user=None
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        from fastapi import Request, Response

        request, response, user = Request({"type": "http", "headers": []}), Response(), mobile_user()
        with patch.object(mobile_api, "_employee_ssot_payload", return_value={"departments": []}) as build:
            result = await mobile_api.mobile_employee_ssot(request, response, user=user)
        build.assert_called_once_with(request, user)
        assert result["data"] == {"departments": []}
        assert response.headers["Cache-Control"] == "private, no-store"


class TestMobileAdminHome:
    @pytest.mark.asyncio
    async def test_require_admin_error(self, mobile_api):
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_admin_home(request=MagicMock(), user=mobile_user())
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with (
            patch(
                "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
                return_value=({"account_kind": "admin"}, None),
            ),
            patch(
                "app.fastapi_routes.mobile_api_extensions._load_market_ai_employee_profile_index",
                new=AsyncMock(return_value=({}, False, "")),
            ),
            patch.object(mobile_api, "_admin_employee_items", return_value=[]),
        ):
            result = await mobile_api.mobile_admin_home(request=MagicMock(), user=mobile_user())
        assert result is not None


@pytest.mark.parametrize("enterprise", [False, True])
def test_migrated_management_manifest_keeps_mobile_plane(mobile_api, monkeypatch, enterprise):
    from app.mod_sdk import product_plane

    monkeypatch.setattr(product_plane, "is_enterprise_client_plane", lambda: enterprise)
    monkeypatch.delenv("XCAGI_ADMIN_MODS_ROOT", raising=False)
    monkeypatch.delenv("XCAGI_ADMIN_MODS_DIR", raising=False)
    result = mobile_api._admin_employee_manifest("top-architect")
    if enterprise:
        assert result == {}
    else:
        assert result["id"] == "top-architect"
        assert result["name"]


@pytest.mark.usefixtures("offline_circle_reports")
class TestAdminEmployeeItems:
    def test_market_profiles_none(self, mobile_api):
        """branch [432,433] not taken: market_profiles=None."""
        raw = {"id": "emp1", "name": "Bob"}
        with (
            patch(
                "app.fastapi_routes.mobile_api_extensions._load_admin_duty_records",
                return_value=[raw],
            ),
            patch(
                "app.fastapi_routes.mobile_api_extensions._compact_text",
                side_effect=lambda x: x or "",
            ),
            patch("app.fastapi_routes.mobile_api_extensions._apply_market_profile"),
            patch(
                "app.fastapi_routes.mobile_api_extensions._admin_employee_match_keys",
                return_value=[],
            ),
        ):
            result = mobile_api._admin_employee_items(market_profiles=None)
        assert any(i["id"] == "emp1" for i in result)

    def test_market_profiles_truthy_profile_found(self, mobile_api):
        """branch [432,433],[459,460]: profile found in market_profiles."""
        raw = {"id": "emp2", "name": "Carol"}
        profiles = {"key1": {"market_avatar": "http://x/c.png"}}
        with (
            patch(
                "app.fastapi_routes.mobile_api_extensions._load_admin_duty_records",
                return_value=[raw],
            ),
            patch(
                "app.fastapi_routes.mobile_api_extensions._compact_text",
                side_effect=lambda x: x or "",
            ),
            patch("app.fastapi_routes.mobile_api_extensions._apply_market_profile"),
            patch(
                "app.fastapi_routes.mobile_api_extensions._admin_employee_match_keys",
                return_value=["key1"],
            ),
        ):
            result = mobile_api._admin_employee_items(market_profiles=profiles)
        assert any(i["id"] == "emp2" for i in result)

    def test_market_profiles_truthy_profile_not_found(self, mobile_api):
        """branch [460,464]: none of the match keys found in profiles."""
        raw = {"id": "emp3", "name": "Dave"}
        profiles = {"other_key": {"data": 1}}
        with (
            patch(
                "app.fastapi_routes.mobile_api_extensions._load_admin_duty_records",
                return_value=[raw],
            ),
            patch(
                "app.fastapi_routes.mobile_api_extensions._compact_text",
                side_effect=lambda x: x or "",
            ),
            patch("app.fastapi_routes.mobile_api_extensions._apply_market_profile"),
            patch(
                "app.fastapi_routes.mobile_api_extensions._admin_employee_match_keys",
                return_value=["missing"],
            ),
        ):
            result = mobile_api._admin_employee_items(market_profiles=profiles)
        assert any(i["id"] == "emp3" for i in result)


@pytest.mark.usefixtures("offline_circle_reports")
class TestAdminDutyModItem:
    def test_no_employees_returns_none(self, mobile_api):
        """branch [475,476]: no employees → None."""
        with patch.object(mobile_api, "_admin_employee_items", return_value=[]):
            result = mobile_api._admin_duty_mod_item()
        assert result is None

    def test_with_employees_returns_dict(self, mobile_api):
        """branch [475,477]: employees present → mod dict."""
        emps = [{"id": "e1"}]
        with patch.object(mobile_api, "_admin_employee_items", return_value=emps):
            result = mobile_api._admin_duty_mod_item()
        assert result is not None
        assert result["id"] == "admin-duty-employees"


@pytest.mark.usefixtures("offline_circle_reports")
class TestUpsertAdminDutyModItem:
    def test_no_duty_mod_returns_early(self, mobile_api):
        """branch [499,500]: duty_mod is None → return immediately."""
        items: list = []
        with patch.object(mobile_api, "_admin_duty_mod_item", return_value=None):
            mobile_api._upsert_admin_duty_mod_item(items)
        assert items == []

    def test_existing_item_without_workflow_employees(self, mobile_api):
        """branch [503,504],[505,506]: existing item matches id + has no employees → inject."""
        duty = {"id": "admin-duty-employees", "workflow_employees": [{"id": "e1"}]}
        items = [{"id": "admin-duty-employees", "workflow_employees": []}]
        with patch.object(mobile_api, "_admin_duty_mod_item", return_value=duty):
            mobile_api._upsert_admin_duty_mod_item(items)
        assert items[0]["workflow_employees"] == duty["workflow_employees"]

    def test_existing_item_with_workflow_employees(self, mobile_api):
        """branch [505,507]: existing item has employees → leave unchanged, return."""
        existing_emps = [{"id": "existing"}]
        duty = {"id": "admin-duty-employees", "workflow_employees": [{"id": "e1"}]}
        items = [{"id": "admin-duty-employees", "workflow_employees": existing_emps}]
        with patch.object(mobile_api, "_admin_duty_mod_item", return_value=duty):
            mobile_api._upsert_admin_duty_mod_item(items)
        assert items[0]["workflow_employees"] == existing_emps

    def test_no_matching_item_inserts_at_front(self, mobile_api):
        """branch [502,503] not taken → insert at index 0."""
        duty = {"id": "admin-duty-employees", "workflow_employees": [{"id": "e1"}]}
        items: list = [{"id": "other-mod"}]
        with patch.object(mobile_api, "_admin_duty_mod_item", return_value=duty):
            mobile_api._upsert_admin_duty_mod_item(items)
        assert items[0]["id"] == "admin-duty-employees"


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAdminEmployees:
    @pytest.mark.asyncio
    async def test_require_admin_error(self, mobile_api):
        """branch [1118,1119]: _require_mobile_admin returns err → return err."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_admin_employees(request=MagicMock(), user=mobile_user())
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        """branch [1118,1120]: err is None → proceed."""
        with (
            patch(
                "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
                return_value=({}, None),
            ),
            patch(
                "app.fastapi_routes.mobile_api_extensions._load_market_ai_employee_profile_index",
                new=AsyncMock(return_value=({}, False, "")),
            ),
            patch.object(mobile_api, "_admin_employee_items", return_value=[]),
        ):
            result = await mobile_api.mobile_admin_employees(request=MagicMock(), user=mobile_user())
        assert result is not None


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAdminFeatures:
    @pytest.mark.asyncio
    async def test_require_admin_error(self, mobile_api):
        """branch [1136,1137]: err is not None."""
        err_resp = MagicMock()
        err_resp.status_code = 401
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_admin_features(request=MagicMock(), user=None)
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        """branch [1136,1138]: err is None → return features."""
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=({}, None),
        ):
            result = await mobile_api.mobile_admin_features(request=MagicMock(), user=mobile_user())
        assert result is not None
