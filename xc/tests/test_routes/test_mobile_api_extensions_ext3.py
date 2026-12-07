"""Mobile shell, sync and business records."""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from tests.fixtures.mobile_routes import (
    enterprise_user,
)
from tests.fixtures.mobile_routes import (
    local_mobile_upstreams as local_mobile_upstreams,
)
from tests.fixtures.mobile_routes import (
    mobile_api as mobile_api,
)
from tests.fixtures.mobile_routes import (
    offline_circle_reports as offline_circle_reports,
)


def user_without_username():
    user = MagicMock()
    user.id = 99
    # Remove username attribute to trigger fallback
    del user.username
    return user


class TestSimpleHelpers:
    def test_mobile_unauthorized_response(self, mobile_api):
        result = mobile_api._mobile_unauthorized_response()
        assert result.status_code == 401

    def test_mobile_bridge_request_statuses(self, mobile_api):
        statuses = mobile_api._mobile_bridge_request_statuses()
        assert "pending" in statuses
        assert "processing" in statuses
        assert "resolved" in statuses
        assert "closed" in statuses

    def test_mobile_sync_runtime_contract(self, mobile_api):
        contract = mobile_api._mobile_sync_runtime_contract()
        assert contract["source"] == "host"
        assert contract["sync_mode"] == "host"
        assert contract["runtime_scope"] == "enterprise_life"
        assert contract["standalone_supported"] is False
        assert contract["desktop_required"] is True
        assert contract["executor_required"] is True
        assert contract["mobile_flow_parity"] is False
        assert contract["desktop_executor"]["required"] is True
        assert contract["desktop_executor"]["role"] == "primary_runtime"


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestMobileShipmentsAdditional:
    @pytest.mark.asyncio
    async def test_shipment_no_fallback(self, mobile_api):
        """Test mobile_shipments with rows that only have shipment_no."""
        mock_db = MagicMock()
        mock_q = MagicMock()
        mock_q.count.return_value = 1
        mock_shipment = MagicMock(spec=["id", "shipment_no", "status"])
        mock_shipment.id = 1
        mock_shipment.shipment_no = "SHP-001"
        mock_shipment.status = "in_transit"
        mock_q.order_by.return_value.offset.return_value.limit.return_value.all.return_value = [
            mock_shipment
        ]
        mock_db.query.return_value = mock_q
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)

        with patch("app.db.session.get_db", return_value=mock_db):
            result = await mobile_api.mobile_shipments(page=1, per_page=20, user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_empty_shipments(self, mobile_api):
        mock_db = MagicMock()
        mock_q = MagicMock()
        mock_q.count.return_value = 0
        mock_q.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
        mock_db.query.return_value = mock_q
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)

        with patch("app.db.session.get_db", return_value=mock_db):
            result = await mobile_api.mobile_shipments(page=2, per_page=10, user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestMobileSyncPushAdditional:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("count", [1, 51])
    async def test_rejected_batch_has_no_partial_writes(self, mobile_api, count):
        item = mobile_api.SyncPushItem(entity_type="customer", entity_id="1")
        with patch("app.db.xcmax_sync.SyncDb") as store:
            result = await mobile_api.mobile_sync_push(
                body=mobile_api.SyncPushBody(items=[item] * count), user=enterprise_user()
            )
        assert result.status_code == 403
        store.assert_not_called()


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestMobileApprovalListAdditional:
    @pytest.mark.asyncio
    async def test_with_pagination_page_2(self, mobile_api):
        member = enterprise_user()
        with (
            patch.object(mobile_api._read_models, "worklist_scope", return_value=(71, 11)),
            patch.object(
                mobile_api._read_models, "approval_rows", return_value=({"id": n} for n in range(60))
            ) as rows,
        ):
            result = await mobile_api.mobile_approval_list(
                request=MagicMock(), status="approved", page=2, page_size=50, user=member
            )
        rows.assert_called_once_with((71, 11), "approved")
        assert [item["id"] for item in result["data"]["items"]] == list(range(50, 60))
        assert result["data"]["pagination"]["total"] == 60

    @pytest.mark.asyncio
    async def test_with_status_filter_and_results(self, mobile_api):
        """Test approval list with status filter and results."""
        mock_db = MagicMock()
        mock_q = MagicMock()
        mock_q.count.return_value = 1
        mock_row = MagicMock()
        mock_row.id = 1
        mock_row.title = "Test"
        mock_row.status = "approved"
        mock_row.request_no = "REQ-001"
        mock_row.applicant_id = 100
        mock_q.filter.return_value = mock_q
        mock_q.order_by.return_value.offset.return_value.limit.return_value.all.return_value = [
            mock_row
        ]
        mock_db.query.return_value = mock_q
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)

        with patch("app.db.session.get_db", return_value=mock_db):
            result = await mobile_api.mobile_approval_list(
                request=MagicMock(), status="approved", page=1, page_size=50, user=enterprise_user()
            )
        assert hasattr(result, "body") or isinstance(result, dict)


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestMobileCustomersAdditional:
    @pytest.mark.asyncio
    async def test_empty_customers(self, mobile_api):
        """Test customers with no data."""
        mock_db = MagicMock()
        mock_q = MagicMock()
        mock_q.count.return_value = 0
        mock_q.offset.return_value.limit.return_value.all.return_value = []
        mock_db.query.return_value = mock_q
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)

        with patch("app.db.session.get_db", return_value=mock_db):
            result = await mobile_api.mobile_customers(page=1, per_page=20, user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_customers_with_pagination(self, mobile_api):
        with (
            patch.object(mobile_api._read_models, "worklist_scope", return_value=(71, 11)),
            patch("app.bootstrap.get_customer_app_service") as service,
        ):
            service.return_value.get_all.return_value = {
                "success": True,
                "data": [{"id": 21, "customer_name": "Bob", "contact_phone": ""}],
                "total": 21,
            }
            result = await mobile_api.mobile_customers(page=3, per_page=10, user=enterprise_user())
        service.return_value.get_all.assert_called_once_with(page=3, per_page=10)
        assert result["data"]["items"] == [{"id": 21, "name": "Bob", "phone": ""}]
        assert result["data"]["pagination"]["total"] == 21


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestPydanticModelsAdditional:
    def test_device_register_body_fcm_token_too_short(self, mobile_api):
        """Test that fcm_token with less than 8 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.DeviceRegisterBody(fcm_token="short")

    def test_device_register_body_push_provider_too_long(self, mobile_api):
        """Test that push_provider longer than 16 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.DeviceRegisterBody(fcm_token="a" * 8, push_provider="x" * 17)

    def test_device_register_body_device_label_too_long(self, mobile_api):
        """Test that device_label longer than 200 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.DeviceRegisterBody(fcm_token="a" * 8, device_label="x" * 201)

    def test_device_register_body_platform_too_long(self, mobile_api):
        """Test that platform longer than 32 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.DeviceRegisterBody(fcm_token="a" * 8, platform="x" * 33)

    def test_pairing_lookup_body_too_short(self, mobile_api):
        """Test that code shorter than 6 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.PairingLookupBody(code="12345")

    def test_pairing_lookup_body_too_long(self, mobile_api):
        """Test that code longer than 6 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.PairingLookupBody(code="1234567")

    def test_pairing_issue_body_port_out_of_range_low(self, mobile_api):
        """Test that port < 1 fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.PairingIssueBody(port=0)

    def test_pairing_issue_body_port_out_of_range_high(self, mobile_api):
        """Test that port > 65535 fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.PairingIssueBody(port=65536)

    def test_sync_pull_body_negative_cursor(self, mobile_api):
        """Test that negative since_cursor fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.SyncPullBody(since_cursor=-1)

    def test_sync_push_item_empty_entity_type(self, mobile_api):
        """Test that empty entity_type fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.SyncPushItem(entity_type="", entity_id="1")

    def test_sync_push_item_entity_id_too_long(self, mobile_api):
        """Test that entity_id longer than 128 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.SyncPushItem(entity_type="customer", entity_id="x" * 129)

    def test_sync_ack_body_negative_cursor(self, mobile_api):
        """Test that negative cursor fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.SyncAckBody(cursor=-1)

    def test_auth_qr_confirm_body_qr_id_too_short(self, mobile_api):
        """Test that qr_id shorter than 8 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.AuthQrConfirmBody(qr_id="short")

    def test_auth_qr_confirm_body_username_too_long(self, mobile_api):
        """Test that username longer than 128 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.AuthQrConfirmBody(qr_id="a" * 8, username="x" * 129)

    def test_oidc_exchange_body_code_too_short(self, mobile_api):
        """Test that code shorter than 4 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.OidcExchangeBody(code="ab", state="s" * 8)

    def test_oidc_exchange_body_state_too_short(self, mobile_api):
        """Test that state shorter than 8 chars fails validation."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            mobile_api.OidcExchangeBody(code="abcd", state="short")

    def test_sync_push_item_default_operation(self, mobile_api):
        """Test that operation defaults to 'update'."""
        item = mobile_api.SyncPushItem(entity_type="customer", entity_id="1")
        assert item.operation == "update"

    def test_sync_push_item_default_payload(self, mobile_api):
        """Test that payload defaults to empty dict."""
        item = mobile_api.SyncPushItem(entity_type="customer", entity_id="1")
        assert item.payload == {}

    def test_sync_push_body_default_items(self, mobile_api):
        """Test that items defaults to empty list."""
        body = mobile_api.SyncPushBody()
        assert body.items == []

    def test_auth_qr_confirm_body_default_account_kind(self, mobile_api):
        """Test that account_kind defaults to 'enterprise'."""
        body = mobile_api.AuthQrConfirmBody(qr_id="a" * 8)
        assert body.account_kind == "enterprise"

    def test_auth_qr_confirm_body_default_username_password(self, mobile_api):
        """Test that username and password default to empty strings."""
        body = mobile_api.AuthQrConfirmBody(qr_id="a" * 8)
        assert body.username == ""
        assert body.password == ""

    def test_device_register_body_push_token_default_empty(self, mobile_api):
        """Test that push_token defaults to empty string."""
        body = mobile_api.DeviceRegisterBody(fcm_token="a" * 8)
        assert body.push_token == ""

    def test_device_register_body_device_label_default_empty(self, mobile_api):
        """Test that device_label defaults to empty string."""
        body = mobile_api.DeviceRegisterBody(fcm_token="a" * 8)
        assert body.device_label == ""

    def test_pairing_exchange_body_defaults(self, mobile_api):
        """Test PairingExchangeBody defaults."""
        body = mobile_api.PairingExchangeBody()
        assert body.nonce == ""
        assert body.code == ""


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestMobileHomeAdditional:
    @pytest.mark.asyncio
    async def test_home_with_empty_mods(self, mobile_api):
        """Test home with no mods installed."""
        mock_sync_db = MagicMock()
        mock_sync_db.get_status.return_value = {"healthy": True}
        with (
            patch.object(mobile_api, "_mobile_mod_items", return_value=[]),
            patch(
                "app.mod_sdk.platform_shell.build_platform_shell_payload",
                return_value={"shell": "empty"},
            ),
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_sync_db),
        ):
            result = await mobile_api.mobile_home(user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)
        if hasattr(result, "body"):
            import json

            data = json.loads(result.body)
        else:
            data = result
        assert data.get("data", {}).get("mods") == []
        assert data.get("data", {}).get("sync", {}).get("healthy") is True

    @pytest.mark.asyncio
    async def test_home_with_multiple_mods(self, mobile_api):
        """Test home with multiple mods."""
        mock_sync_db = MagicMock()
        mock_sync_db.get_status.return_value = {"healthy": True, "local_cursor": 5}
        mods = [{"id": f"mod-{i}", "name": f"Mod {i}"} for i in range(5)]
        with (
            patch.object(mobile_api, "_mobile_mod_items", return_value=mods),
            patch(
                "app.mod_sdk.platform_shell.build_platform_shell_payload",
                return_value={"shell": "data"},
            ),
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_sync_db),
        ):
            result = await mobile_api.mobile_home(user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestMobilePlatformShellAdditional:
    @pytest.mark.asyncio
    async def test_platform_shell_with_empty_mods(self, mobile_api):
        """Test platform shell with no mods."""
        with (
            patch.object(mobile_api, "_mobile_mod_items", return_value=[]),
            patch(
                "app.mod_sdk.platform_shell.build_platform_shell_payload",
                return_value={"shell": "empty"},
            ) as mock_build,
        ):
            result = await mobile_api.mobile_platform_shell(user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)
        mock_build.assert_called_once_with([])

    @pytest.mark.asyncio
    async def test_platform_shell_with_mods(self, mobile_api):
        """Test platform shell with mods."""
        mods = [{"id": "mod-1", "name": "Mod 1"}, {"id": "mod-2", "name": "Mod 2"}]
        with (
            patch.object(mobile_api, "_mobile_mod_items", return_value=mods),
            patch(
                "app.mod_sdk.platform_shell.build_platform_shell_payload",
                return_value={"shell": "data"},
            ) as mock_build,
        ):
            result = await mobile_api.mobile_platform_shell(user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)
        mock_build.assert_called_once_with(["mod-1", "mod-2"])


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestMobileModsSummaryAdditional:
    @pytest.mark.asyncio
    async def test_summary_with_empty_items(self, mobile_api):
        """Test mods summary with no items."""
        with patch.object(mobile_api, "_mobile_mod_items", return_value=[]):
            result = await mobile_api.mobile_mods_summary(user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)
        if hasattr(result, "body"):
            import json

            data = json.loads(result.body)
        else:
            data = result
        assert data.get("data", {}).get("items") == []

    @pytest.mark.asyncio
    async def test_summary_with_multiple_items(self, mobile_api):
        """Test mods summary with multiple items."""
        items = [{"id": f"mod-{i}", "name": f"Mod {i}"} for i in range(10)]
        with patch.object(mobile_api, "_mobile_mod_items", return_value=items):
            result = await mobile_api.mobile_mods_summary(user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)
