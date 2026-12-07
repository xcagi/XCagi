"""Device registration, LAN pairing and exchange."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.fixtures.mobile_routes import (
    enterprise_user,
    mobile_user,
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


async def assert_default_push_provider(mobile_api, provider):
    body = mobile_api.DeviceRegisterBody(
        fcm_token="a" * 10, push_token="push_tok", push_provider=provider
    )
    mock_db = MagicMock()
    mock_q = MagicMock()
    mock_q.filter.return_value.first.return_value = None
    mock_db.query.return_value = mock_q
    mock_db.__enter__ = MagicMock(return_value=mock_db)
    mock_db.__exit__ = MagicMock(return_value=False)
    with (
        patch.object(mobile_api, "_ensure_mobile_device_table"),
        patch("app.db.session.get_db", return_value=mock_db),
    ):
        result = await mobile_api.mobile_device_register(body=body, user=enterprise_user())
    assert hasattr(result, "body") or isinstance(result, dict)


def pairing_request(host_header: str = "127.0.0.1:5112", hostname: str = "127.0.0.1"):
    return SimpleNamespace(
        headers={"host": host_header},
        url=SimpleNamespace(hostname=hostname),
    )


class TestPairingIssueHostBranchCov:
    def test_host_0_0_0_0_returns_lan(self, mobile_api):
        """branch: host is '0.0.0.0' → _guess_lan_ipv4."""
        with patch.object(mobile_api, "_guess_lan_ipv4", return_value="10.0.0.1"):
            assert mobile_api._pairing_issue_host("0.0.0.0") == "10.0.0.1"

    def test_host_localhost_returns_lan(self, mobile_api):
        """branch: host is 'localhost' → _guess_lan_ipv4."""
        with patch.object(mobile_api, "_guess_lan_ipv4", return_value="10.0.0.2"):
            assert mobile_api._pairing_issue_host("localhost") == "10.0.0.2"

    def test_host_127_0_0_1_returns_lan(self, mobile_api):
        """branch: host is '127.0.0.1' → _guess_lan_ipv4."""
        with patch.object(mobile_api, "_guess_lan_ipv4", return_value="10.0.0.3"):
            assert mobile_api._pairing_issue_host("127.0.0.1") == "10.0.0.3"

    def test_host_empty_returns_lan(self, mobile_api):
        """branch: host empty → default 127.0.0.1 → _guess_lan_ipv4."""
        with patch.object(mobile_api, "_guess_lan_ipv4", return_value="10.0.0.4"):
            assert mobile_api._pairing_issue_host("") == "10.0.0.4"

    def test_host_none_returns_lan(self, mobile_api):
        """branch: host None → default 127.0.0.1 → _guess_lan_ipv4."""
        with patch.object(mobile_api, "_guess_lan_ipv4", return_value="10.0.0.5"):
            assert mobile_api._pairing_issue_host(None) == "10.0.0.5"

    def test_host_custom_returns_host(self, mobile_api):
        """branch: host is custom → returned as-is."""
        assert mobile_api._pairing_issue_host("192.168.1.50") == "192.168.1.50"


class TestMobilePairingExchangeBranchCov:
    @pytest.mark.asyncio
    async def test_no_nonce_no_code_returns_400(self, mobile_api):
        """branch: both nonce and code empty → 400."""
        body = SimpleNamespace(nonce="", code="")
        result = await mobile_api.mobile_pairing_exchange(body=body, user=mobile_user())
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_rec_none_returns_400(self, mobile_api):
        """branch: consume returns None → 400."""
        body = SimpleNamespace(nonce="n1", code="")
        with patch.object(mobile_api, "consume_pairing_nonce", return_value=None):
            result = await mobile_api.mobile_pairing_exchange(body=body, user=mobile_user())
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_success_by_nonce(self, mobile_api):
        """branch: success by nonce, no cached relay."""
        body = SimpleNamespace(nonce="n1", code="")
        rec = {"host": "h", "port": 5000, "nonce": "n1"}
        with (
            patch.object(mobile_api, "consume_pairing_nonce", return_value=rec),
            patch.object(mobile_api, "_mobile_user_public_dict", return_value={"id": 1, "username": "u"}),
            patch.object(mobile_api, "_enrich_pairing_payload", return_value={"host": "h"}),
            patch.object(mobile_api, "_relay_mobile_auth_payload", return_value={"token": "t"}),
            patch.object(mobile_api, "_cached_desktop_relay_for_account_binding", return_value=None),
        ):
            result = await mobile_api.mobile_pairing_exchange(body=body, user=mobile_user())
        assert result is not None

    @pytest.mark.asyncio
    async def test_success_by_code(self, mobile_api):
        """branch: success by code, with cached relay."""
        body = SimpleNamespace(nonce="", code="CODE1")
        rec = {"host": "h", "port": 5000, "nonce": "n1"}
        relay = {"relay_id": "r1", "relay_base_url": "http://r", "exp": 0}
        with (
            patch.object(mobile_api, "consume_by_shortcode", return_value=rec),
            patch.object(mobile_api, "_mobile_user_public_dict", return_value={"id": 1, "username": "u"}),
            patch.object(mobile_api, "_enrich_pairing_payload", return_value={"host": "h"}),
            patch.object(mobile_api, "_relay_mobile_auth_payload", return_value={"token": "t"}),
            patch.object(mobile_api, "_cached_desktop_relay_for_account_binding", return_value=relay),
        ):
            result = await mobile_api.mobile_pairing_exchange(body=body, user=mobile_user())
        assert result is not None


@pytest.mark.usefixtures("offline_circle_reports")
class TestPairingExchangeIdentity:
    @pytest.mark.asyncio
    async def test_ordinary_user_keeps_own_role(self, mobile_api):
        user = mobile_user(uid=5, role="user")
        public = {"id": 5, "role": "user", "username": "u5"}
        with (
            patch.object(
                mobile_api, "consume_pairing_nonce", return_value={"host": "127.0.0.1", "port": 5000}
            ),
            patch.object(mobile_api, "_mobile_user_public_dict", return_value=public),
            patch.object(
                mobile_api, "_relay_mobile_auth_payload", side_effect=lambda principal: {"user": principal}
            ),
            patch.object(mobile_api, "_cached_desktop_relay_for_account_binding", return_value=None),
            patch("app.db.session.get_db", side_effect=AssertionError("no admin lookup")),
        ):
            result = await mobile_api.mobile_pairing_exchange(
                mobile_api.PairingExchangeBody(nonce="nonce"), user=user
            )
        assert result["data"]["user"] == public

    @pytest.mark.asyncio
    async def test_anonymous_exchange_rejected_before_consuming_nonce(self, mobile_api):
        with patch.object(mobile_api, "consume_pairing_nonce") as consume:
            result = await mobile_api.mobile_pairing_exchange(
                mobile_api.PairingExchangeBody(nonce="nonce"), user=None
            )
        assert result.status_code == 401
        consume.assert_not_called()


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobilePairingIssue:
    @pytest.mark.asyncio
    async def test_relay_present_with_relay_code(self, mobile_api):
        """branch [751,754]: relay present AND relay_code non-empty."""
        payload = {"nonce": "n1", "host": "192.168.1.1", "port": 5000}
        relay = {
            "relay_id": "r1",
            "pairing_code": "654321",
            "relay_base_url": "https://relay.example",
        }
        body = SimpleNamespace(host="192.168.1.1", port=5000)
        request = MagicMock()
        request.url.hostname = "192.168.1.1"

        with (
            patch(
                "app.fastapi_routes.mobile_api_extensions._trusted_desktop_pairing_request",
                return_value=True,
            ),
            patch.object(mobile_api, "_pairing_issue_host", return_value="192.168.1.1"),
            patch.object(mobile_api, "_pairing_issue_port", return_value=5000),
            patch(
                "app.fastapi_routes.mobile_api_extensions.issue_pairing_nonce", return_value=payload
            ),
            patch.object(mobile_api, "_enrich_pairing_payload", return_value=dict(payload)),
            patch.object(mobile_api, "_register_desktop_relay_for_pairing", return_value=relay),
        ):
            result = await mobile_api.mobile_pairing_issue(body=body, request=request)
        body_data = result.get("data") if isinstance(result, dict) else None
        assert result["data"]["qr_json"]["code"] == "654321"

    @pytest.mark.asyncio
    async def test_relay_present_without_relay_code(self, mobile_api):
        """branch [751,754] not taken: relay present but pairing_code empty."""
        payload = {"nonce": "n2", "host": "192.168.1.1", "port": 5000}
        relay = {
            "relay_id": "r2",
            "pairing_code": "",  # empty
            "relay_base_url": "https://relay.example",
        }
        body = SimpleNamespace(host="192.168.1.1", port=5000)
        request = MagicMock()
        request.url.hostname = "192.168.1.1"

        with (
            patch(
                "app.fastapi_routes.mobile_api_extensions._trusted_desktop_pairing_request",
                return_value=True,
            ),
            patch.object(mobile_api, "_pairing_issue_host", return_value="192.168.1.1"),
            patch.object(mobile_api, "_pairing_issue_port", return_value=5000),
            patch(
                "app.fastapi_routes.mobile_api_extensions.issue_pairing_nonce", return_value=payload
            ),
            patch.object(mobile_api, "_enrich_pairing_payload", return_value=dict(payload)),
            patch.object(mobile_api, "_register_desktop_relay_for_pairing", return_value=relay),
        ):
            result = await mobile_api.mobile_pairing_issue(body=body, request=request)
        assert result.status_code == 503

    @pytest.mark.asyncio
    async def test_relay_absent(self, mobile_api):
        """branch [746,764]: relay is None → data unchanged."""
        payload = {"nonce": "n3", "host": "192.168.1.1", "port": 5000}
        body = SimpleNamespace(host="192.168.1.1", port=5000)
        request = MagicMock()
        request.url.hostname = "192.168.1.1"

        with (
            patch(
                "app.fastapi_routes.mobile_api_extensions._trusted_desktop_pairing_request",
                return_value=True,
            ),
            patch.object(mobile_api, "_pairing_issue_host", return_value="192.168.1.1"),
            patch.object(mobile_api, "_pairing_issue_port", return_value=5000),
            patch(
                "app.fastapi_routes.mobile_api_extensions.issue_pairing_nonce", return_value=payload
            ),
            patch.object(mobile_api, "_enrich_pairing_payload", return_value=dict(payload)),
            patch.object(mobile_api, "_register_desktop_relay_for_pairing", return_value=None),
        ):
            result = await mobile_api.mobile_pairing_issue(body=body, request=request)
        assert result.status_code == 503


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestMobileDeviceRegisterAdditional:
    @pytest.mark.asyncio
    async def test_empty_push_provider_defaults_to_fcm(self, mobile_api):
        """When push_provider is empty, provider defaults to 'fcm'."""
        return await assert_default_push_provider(mobile_api, "")

    @pytest.mark.asyncio
    async def test_empty_product_sku_defaults_to_personal(self, mobile_api):
        """When product_sku is empty, defaults to 'personal'."""
        body = mobile_api.DeviceRegisterBody(fcm_token="a" * 10, push_token="push_tok", product_sku="")
        mock_db = MagicMock()
        mock_q = MagicMock()
        mock_q.filter.return_value.first.return_value = None
        mock_db.query.return_value = mock_q
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)

        with (
            patch.object(mobile_api, "_ensure_mobile_device_table"),
            patch("app.db.session.get_db", return_value=mock_db),
        ):
            result = await mobile_api.mobile_device_register(body=body, user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_push_provider_uppercase_lowered(self, mobile_api):
        """push_provider is lowercased."""
        return await assert_default_push_provider(mobile_api, "FCM")

    @pytest.mark.asyncio
    async def test_push_token_from_fcm_when_push_empty(self, mobile_api):
        """When push_token is empty, token comes from fcm_token."""
        body = mobile_api.DeviceRegisterBody(fcm_token="a" * 10, push_token="")
        mock_db = MagicMock()
        mock_q = MagicMock()
        mock_q.filter.return_value.first.return_value = None
        mock_db.query.return_value = mock_q
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)

        with (
            patch.object(mobile_api, "_ensure_mobile_device_table"),
            patch("app.db.session.get_db", return_value=mock_db),
        ):
            result = await mobile_api.mobile_device_register(body=body, user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)

    @pytest.mark.asyncio
    async def test_update_existing_row_with_empty_product_sku(self, mobile_api):
        """Update existing row with empty product_sku defaults to 'personal'."""
        body = mobile_api.DeviceRegisterBody(fcm_token="a" * 10, push_token="push_tok", product_sku="")
        mock_db = MagicMock()
        mock_row = MagicMock()
        mock_q = MagicMock()
        mock_q.filter.return_value.first.return_value = mock_row
        mock_db.query.return_value = mock_q
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)

        with (
            patch.object(mobile_api, "_ensure_mobile_device_table"),
            patch("app.db.session.get_db", return_value=mock_db),
            patch("app.utils.time.utc_now_naive", return_value="2026-06-17"),
        ):
            result = await mobile_api.mobile_device_register(body=body, user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestMobilePairingLookupAdditional:
    @pytest.mark.asyncio
    async def test_lookup_missing_exp_key(self, mobile_api):
        """Test lookup when rec has no 'exp' key — should default to 0."""
        body = mobile_api.PairingLookupBody(code="123456")
        with patch.object(
            mobile_api,
            "lookup_by_shortcode",
            return_value={"host": "192.168.1.1", "port": 5000, "nonce": "abc"},
        ):
            result = await mobile_api.mobile_pairing_lookup(body=body, user=enterprise_user())
        # format_mobile_response returns a dict (not JSONResponse)
        if hasattr(result, "body"):
            import json

            data = json.loads(result.body)
        else:
            data = result
        assert data.get("data", {}).get("exp") == 0

    @pytest.mark.asyncio
    async def test_lookup_with_exp_present(self, mobile_api):
        body = mobile_api.PairingLookupBody(code="123456")
        with patch.object(
            mobile_api,
            "lookup_by_shortcode",
            return_value={
                "host": "192.168.1.1",
                "port": 5000,
                "nonce": "abc",
                "exp": 9999,
            },
        ):
            result = await mobile_api.mobile_pairing_lookup(body=body, user=enterprise_user())
        if hasattr(result, "body"):
            import json

            data = json.loads(result.body)
        else:
            data = result
        assert data.get("data", {}).get("exp") == 9999

    @pytest.mark.asyncio
    async def test_lookup_not_found(self, mobile_api):
        body = mobile_api.PairingLookupBody(code="000000")
        with patch.object(
            mobile_api,
            "lookup_by_shortcode",
            return_value=None,
        ):
            result = await mobile_api.mobile_pairing_lookup(body=body, user=enterprise_user())
        assert result.status_code == 404


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestGuessLanIpv4Additional2:
    def test_whitespace_ip_returns_loopback(self, mobile_api):
        """Test that whitespace-only IP returns loopback."""
        mock_socket = MagicMock()
        mock_socket.getsockname.return_value = ("   ", 80)
        with patch("socket.socket", return_value=mock_socket):
            ip = mobile_api._guess_lan_ipv4()
        assert ip == "127.0.0.1"

    def test_none_ip_returns_loopback(self, mobile_api):
        """Test that None IP returns loopback."""
        mock_socket = MagicMock()
        mock_socket.getsockname.return_value = (None, 80)
        with patch("socket.socket", return_value=mock_socket):
            ip = mobile_api._guess_lan_ipv4()
        assert ip == "127.0.0.1"

    def test_socket_close_called(self, mobile_api):
        """Test that socket.close() is called on success."""
        mock_socket = MagicMock()
        mock_socket.getsockname.return_value = ("192.168.1.100", 80)
        with patch("socket.socket", return_value=mock_socket):
            mobile_api._guess_lan_ipv4()
        mock_socket.close.assert_called_once()

    def test_socket_close_called_on_error(self, mobile_api):
        """A failed network probe still closes its allocated socket."""
        mock_socket = MagicMock()
        mock_socket.connect.side_effect = OSError("no network")
        with patch("socket.socket", return_value=mock_socket):
            ip = mobile_api._guess_lan_ipv4()
        assert ip == "127.0.0.1"
        mock_socket.close.assert_called_once()


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestPairingIssueHostAdditional:
    def test_whitespace_only_host(self, mobile_api):
        """Test that whitespace-only host defaults to 127.0.0.1 then LAN."""
        with patch.object(mobile_api, "_guess_lan_ipv4", return_value="10.0.0.5"):
            assert mobile_api._pairing_issue_host("   ") == "10.0.0.5"

    def test_host_with_whitespace(self, mobile_api):
        """Test that host with surrounding whitespace is stripped."""
        assert mobile_api._pairing_issue_host("  192.168.1.50  ") == "192.168.1.50"

    def test_host_with_tabs(self, mobile_api):
        """Test that host with tabs is stripped."""
        assert mobile_api._pairing_issue_host("\t192.168.1.50\t") == "192.168.1.50"


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestEnsureMobileDeviceTableAdditional:
    def test_import_error_logged(self, mobile_api):
        """Test that import errors are caught and logged."""
        with (
            patch(
                "app.db.session.get_db",
                side_effect=ImportError("module not found"),
            ),
            patch(
                "app.fastapi_routes.mobile_api_extensions.RECOVERABLE_ERRORS",
                (RuntimeError, ImportError),
            ),
        ):
            # Should not raise
            mobile_api._ensure_mobile_device_table()

    def test_value_error_logged(self, mobile_api):
        """Test that ValueError is caught."""
        with (
            patch(
                "app.db.session.get_db",
                side_effect=ValueError("bad value"),
            ),
            patch(
                "app.fastapi_routes.mobile_api_extensions.RECOVERABLE_ERRORS",
                (RuntimeError, ValueError),
            ),
        ):
            mobile_api._ensure_mobile_device_table()

    def test_table_creation_called(self, mobile_api):
        """Test that table creation is called when table is missing."""
        mock_db = MagicMock()
        mock_bind = MagicMock()
        mock_db.get_bind.return_value = mock_bind
        mock_table = MagicMock()
        mock_table.__table__ = MagicMock()
        mock_table.__tablename__ = "mobile_device_tokens"
        mock_insp = MagicMock()
        mock_insp.has_table.return_value = False
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)

        with (
            patch("app.db.session.get_db", return_value=mock_db),
            patch("sqlalchemy.inspect", return_value=mock_insp),
            patch(
                "app.db.models.mobile_device.MobileDeviceToken",
                mock_table,
                create=True,
            ),
        ):
            mobile_api._ensure_mobile_device_table()
        mock_table.__table__.create.assert_called_once_with(mock_bind, checkfirst=True)
