"""Desktop relay tasks and service bridge request delivery."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from starlette.requests import Request

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.mobile_routes import (
    context_db,
    mobile_user,
    recoverable_error,
)
from tests.fixtures.mobile_routes import (
    mobile_admin as mobile_admin,
)
from tests.fixtures.mobile_routes import (
    mobile_api as mobile_api,
)
from tests.fixtures.mobile_routes import (
    offline_circle_reports as offline_circle_reports,
)


class TestCachedDesktopRelayForAccountBinding:
    def test_recoverable_error_returns_none(self, mobile_api):
        """branch: RECOVERABLE_ERRORS → None."""
        with patch(
            "app.domain.shared_services.mobile_relay_desktop_client.cached_desktop_relay_payload",
            side_effect=ValueError("boom"),
        ):
            result = mobile_api._cached_desktop_relay_for_account_binding()
        assert result is None

    def test_relay_none_returns_none(self, mobile_api):
        """branch: relay is None → None."""
        with patch(
            "app.domain.shared_services.mobile_relay_desktop_client.cached_desktop_relay_payload",
            return_value=None,
        ):
            result = mobile_api._cached_desktop_relay_for_account_binding()
        assert result is None

    def test_relay_empty_returns_none(self, mobile_api):
        """branch: relay is empty dict → None."""
        with patch(
            "app.domain.shared_services.mobile_relay_desktop_client.cached_desktop_relay_payload",
            return_value={},
        ):
            result = mobile_api._cached_desktop_relay_for_account_binding()
        assert result is None

    def test_relay_no_relay_id_returns_none(self, mobile_api):
        """branch: relay has no relay_id → None."""
        with patch(
            "app.domain.shared_services.mobile_relay_desktop_client.cached_desktop_relay_payload",
            return_value={"relay_base_url": "http://x"},
        ):
            result = mobile_api._cached_desktop_relay_for_account_binding()
        assert result is None

    def test_relay_empty_relay_id_returns_none(self, mobile_api):
        """branch: relay_id is whitespace → None."""
        with patch(
            "app.domain.shared_services.mobile_relay_desktop_client.cached_desktop_relay_payload",
            return_value={"relay_id": "   "},
        ):
            result = mobile_api._cached_desktop_relay_for_account_binding()
        assert result is None

    def test_relay_without_code_returns_none(self, mobile_api):
        """A cached relay without a valid code cannot be used to bind."""
        with patch(
            "app.domain.shared_services.mobile_relay_desktop_client.cached_desktop_relay_payload",
            return_value={
                "relay_id": "pending-r1",
                "relay_base_url": "http://relay",
                "expires_at": "2026-12-31",
                "exp": 9999,
                "paired": False,
            },
        ):
            result = mobile_api._cached_desktop_relay_for_account_binding()
        assert result is None

    def test_relay_valid_returns_dict(self, mobile_api):
        """branch: paired relay has relay_id → return dict."""
        with patch(
            "app.domain.shared_services.mobile_relay_desktop_client.cached_desktop_relay_payload",
            return_value={
                "relay_id": "r1",
                "pairing_code": "123456",
                "relay_base_url": "http://relay",
                "expires_at": "2026-12-31",
                "exp": 9999,
                "paired": True,
            },
        ):
            result = mobile_api._cached_desktop_relay_for_account_binding()
        assert result is not None
        assert result["relay_id"] == "r1"
        assert result["binding_mode"] == "account_auth"
        assert result["exp"] == 9999

    def test_relay_valid_with_empty_fields(self, mobile_api):
        """branch: paired relay has relay_id but other fields empty."""
        with patch(
            "app.domain.shared_services.mobile_relay_desktop_client.cached_desktop_relay_payload",
            return_value={
                "relay_id": "r2",
                "pairing_code": "654321",
                "relay_base_url": "",
                "expires_at": "",
                "exp": None,
                "paired": True,
            },
        ):
            result = mobile_api._cached_desktop_relay_for_account_binding()
        assert result is not None
        assert result["relay_base_url"] == ""
        assert result["exp"] == 0


class TestMobileRelayDesktopRegister:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        body = SimpleNamespace(
            label="desktop1",
            device_id="dev1",
            capabilities=[],
            relay_base_url="http://relay",
        )
        with (
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
            patch.object(mobile_api, "_pairing_rate_allowed", return_value=True),
        ):
            svc_cls.return_value.register_desktop.return_value = {"relay_id": "r1"}
            result = await mobile_api.mobile_relay_desktop_register(
                body=body, request=SimpleNamespace(scope={"client": ("127.0.0.1", 1234)})
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        body = SimpleNamespace(
            label="desktop1", device_id="dev1", capabilities=[], relay_base_url=""
        )
        with (
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
            patch.object(mobile_api, "_pairing_rate_allowed", return_value=True),
        ):
            svc_cls.return_value.register_desktop.side_effect = err_class("fail")
            result = await mobile_api.mobile_relay_desktop_register(
                body=body, request=SimpleNamespace(scope={"client": ("127.0.0.1", 1234)})
            )
        assert result.status_code == 500


class TestMobileRelayBindAccount:
    @pytest.mark.asyncio
    async def test_uid_zero_returns_401(self, mobile_api):
        body = SimpleNamespace(relay_id="r1", pairing_code="123456")
        with patch.object(mobile_api, "_mobile_user_identity", return_value=(0, "")):
            result = await mobile_api.mobile_relay_bind_account(
                body=body, request=Request({"type": "http", "headers": []}), user=mobile_user(uid=0)
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_desktop_none_returns_404(self, mobile_api):
        body = SimpleNamespace(relay_id="r1", pairing_code="123456")
        with (
            patch.object(mobile_api, "_mobile_user_identity", return_value=(5, "u")),
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
            patch.object(mobile_api, "_pairing_rate_allowed", return_value=True),
        ):
            svc_cls.return_value.bind_mobile_by_account.return_value = None
            result = await mobile_api.mobile_relay_bind_account(
                body=body, request=Request({"type": "http", "headers": []}), user=mobile_user(uid=5)
            )
        assert result.status_code == 404

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        body = SimpleNamespace(relay_id="r1", pairing_code="123456")
        desktop = {"relay_id": "r1", "desktop_id": "d1"}
        with (
            patch.object(mobile_api, "_mobile_user_identity", return_value=(5, "u")),
            patch.object(mobile_api, "_mobile_user_public_dict", return_value={"id": 5}),
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
            patch.object(mobile_api, "_pairing_rate_allowed", return_value=True),
        ):
            svc_cls.return_value.bind_mobile_by_account.return_value = desktop
            result = await mobile_api.mobile_relay_bind_account(
                body=body, request=Request({"type": "http", "headers": []}), user=mobile_user(uid=5)
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        body = SimpleNamespace(relay_id="r1", pairing_code="123456")
        with (
            patch.object(mobile_api, "_mobile_user_identity", return_value=(5, "u")),
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
            patch.object(mobile_api, "_pairing_rate_allowed", return_value=True),
        ):
            svc_cls.return_value.bind_mobile_by_account.side_effect = err_class("fail")
            result = await mobile_api.mobile_relay_bind_account(
                body=body, request=Request({"type": "http", "headers": []}), user=mobile_user(uid=5)
            )
        assert result.status_code == 500


class TestMobileRelayCreateTaskSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api, mobile_admin):
        body = SimpleNamespace(relay_id="r1", kind="test", payload={"a": 1})
        task = {"task_id": "t1", "status": "pending"}
        with (
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
        ):
            svc_cls.return_value.create_task.return_value = task
            result = await mobile_api.mobile_relay_create_task(
                body=body, request=mobile_admin.request, user=mobile_user(uid=5)
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api, mobile_admin):
        err_class = recoverable_error(mobile_api)
        body = SimpleNamespace(relay_id="r1", kind="test", payload={})
        with (
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
        ):
            svc_cls.return_value.create_task.side_effect = err_class("fail")
            result = await mobile_api.mobile_relay_create_task(
                body=body, request=mobile_admin.request, user=mobile_user(uid=5)
            )
        assert result.status_code == 500


class TestMobileRelayTaskStatusSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api, mobile_admin):
        task = {"task_id": "t1", "status": "done"}
        with (
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
        ):
            svc_cls.return_value.get_task.return_value = task
            result = await mobile_api.mobile_relay_task_status(
                task_id="t1", request=mobile_admin.request, user=mobile_user(uid=5)
            )
        assert result is not None


class TestMobileRelayDesktopPollSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        body = SimpleNamespace(relay_id="r1", desktop_token="tok", max_tasks=5)
        data = {"tasks": []}
        with patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls:
            svc_cls.return_value.poll_desktop.return_value = data
            result = await mobile_api.mobile_relay_desktop_poll(body=body)
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        body = SimpleNamespace(relay_id="r1", desktop_token="tok", max_tasks=5)
        with patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls:
            svc_cls.return_value.poll_desktop.side_effect = err_class("fail")
            result = await mobile_api.mobile_relay_desktop_poll(body=body)
        assert result.status_code == 500


class TestMobileRelayDesktopCompleteAdditional:
    @pytest.mark.asyncio
    async def test_success_without_group_report(self, mobile_api):
        """branch: group_report is None → not added to data."""
        body = SimpleNamespace(relay_id="r1", desktop_token="tok", status="done", result={})
        task = {"task_id": "t1", "status": "completed"}
        with (
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
            patch("app.fastapi_routes.mobile_api_extensions.AiGroupChatService") as group_cls,
        ):
            svc_cls.return_value.complete_desktop_task.return_value = task
            group_cls.return_value.append_relay_work_report.return_value = None
            result = await mobile_api.mobile_relay_desktop_complete(task_id="t1", body=body)
        assert result is not None

    @pytest.mark.asyncio
    async def test_group_report_error_continues(self, mobile_api):
        """branch: AiGroupChatService raises RECOVERABLE_ERRORS → continues."""
        err_class = recoverable_error(mobile_api)
        body = SimpleNamespace(relay_id="r1", desktop_token="tok", status="done", result={})
        task = {"task_id": "t1", "status": "completed"}
        with (
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
            patch("app.fastapi_routes.mobile_api_extensions.AiGroupChatService") as group_cls,
        ):
            svc_cls.return_value.complete_desktop_task.return_value = task
            group_cls.return_value.append_relay_work_report.side_effect = err_class("fail")
            result = await mobile_api.mobile_relay_desktop_complete(task_id="t1", body=body)
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        body = SimpleNamespace(relay_id="r1", desktop_token="tok", status="done", result={})
        with patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls:
            svc_cls.return_value.complete_desktop_task.side_effect = err_class("fail")
            result = await mobile_api.mobile_relay_desktop_complete(task_id="t1", body=body)
        assert result.status_code == 500


class TestMobileServiceBridgeRequestRespondHttpEx:
    @pytest.mark.asyncio
    async def test_http_exception_reraised(self, mobile_api):
        """branch: HTTPException is reraised."""
        from fastapi import HTTPException

        body = SimpleNamespace(status="resolved", response="ok", responded_by="admin")
        with patch(
            "app.db.session.get_db", side_effect=HTTPException(status_code=409, detail="conflict")
        ):
            with pytest.raises(HTTPException):
                await mobile_api.mobile_service_bridge_request_respond(
                    request=Request({"type": "http", "headers": []}),
                    request_id=1,
                    body=body,
                    user=mobile_user(),
                )

    @pytest.mark.asyncio
    async def test_generic_exception_returns_500(self, mobile_api):
        """branch: generic Exception → 500."""
        body = SimpleNamespace(status="resolved", response="ok", responded_by="admin")
        with patch("app.db.session.get_db", side_effect=RuntimeError("unexpected")):
            result = await mobile_api.mobile_service_bridge_request_respond(
                request=Request({"type": "http", "headers": []}),
                request_id=1,
                body=body,
                user=mobile_user(),
            )
        assert result.status_code == 500

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        """branch: successful respond."""
        body = SimpleNamespace(status="resolved", response="ok", responded_by="admin")
        mock_db = context_db(MagicMock())
        mock_req = MagicMock()
        mock_req.to_dict.return_value = {"id": 1, "status": "resolved"}
        mock_db.query.return_value.filter.return_value.first.return_value = mock_req
        with patch("app.db.session.get_db", return_value=mock_db):
            result = await mobile_api.mobile_service_bridge_request_respond(
                request=Request({"type": "http", "headers": []}),
                request_id=1,
                body=body,
                user=mobile_user(),
            )
        assert result is not None


@pytest.mark.usefixtures("offline_circle_reports")
class TestRegisterDesktopRelayForPairing:
    def test_disabled_by_env(self, mobile_api, monkeypatch):
        """branch [216,217]: env var set to '0' → returns None immediately."""
        monkeypatch.setenv("XCAGI_RELAY_PAIRING_ENABLED", "0")
        result = mobile_api._register_desktop_relay_for_pairing("192.168.1.1", 5000)
        assert result is None

    def test_non_private_host_returns_none(self, mobile_api, monkeypatch):
        """branch [227,228]: not private host → None."""
        monkeypatch.setenv("XCAGI_RELAY_PAIRING_ENABLED", "1")
        with patch.object(mobile_api, "_host_is_private_or_loopback", return_value=False):
            result = mobile_api._register_desktop_relay_for_pairing("8.8.8.8", 80)
        assert result is None

    def test_relay_error_returns_none(self, mobile_api, monkeypatch):
        """branch: RECOVERABLE_ERRORS during register_desktop_relay → None."""
        monkeypatch.setenv("XCAGI_RELAY_PAIRING_ENABLED", "1")
        err_class = list(mobile_api.RECOVERABLE_ERRORS)[0] if mobile_api.RECOVERABLE_ERRORS else Exception

        with (
            patch.object(mobile_api, "_host_is_private_or_loopback", return_value=True),
            patch(
                "app.application.facades.mobile_relay_facade.register_desktop_relay",
                side_effect=err_class("fail"),
            ),
        ):
            result = mobile_api._register_desktop_relay_for_pairing("192.168.1.1", 5000)
        assert result is None

    def test_relay_unexpected_error_returns_none(self, mobile_api, monkeypatch):
        monkeypatch.setenv("XCAGI_RELAY_PAIRING_ENABLED", "1")

        with (
            patch.object(mobile_api, "_host_is_private_or_loopback", return_value=True),
            patch(
                "app.application.facades.mobile_relay_facade.register_desktop_relay",
                side_effect=RuntimeError("unexpected relay failure"),
            ),
        ):
            result = mobile_api._register_desktop_relay_for_pairing("192.168.1.1", 5000)
        assert result is None

    def test_relay_empty_returns_none(self, mobile_api, monkeypatch):
        """branch: register returns falsy → None."""
        monkeypatch.setenv("XCAGI_RELAY_PAIRING_ENABLED", "1")

        with (
            patch.object(mobile_api, "_host_is_private_or_loopback", return_value=True),
            patch(
                "app.application.facades.mobile_relay_facade.register_desktop_relay",
                return_value=None,
            ),
        ):
            result = mobile_api._register_desktop_relay_for_pairing("192.168.1.1", 5000)
        assert result is None

    def test_relay_success(self, mobile_api, monkeypatch):
        """branch: relay present → returns public_relay without desktop_token."""
        monkeypatch.setenv("XCAGI_RELAY_PAIRING_ENABLED", "1")

        with (
            patch.object(mobile_api, "_host_is_private_or_loopback", return_value=True),
            patch(
                "app.application.facades.mobile_relay_facade.register_desktop_relay",
                return_value={"relay_id": "r1", "desktop_token": "secret", "pairing_code": "1234"},
            ),
        ):
            result = mobile_api._register_desktop_relay_for_pairing("192.168.1.1", 5000)
        assert result is not None
        assert "desktop_token" not in result
        assert result["relay_id"] == "r1"


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileServiceBridgeRequests:
    def _mock_db(self):
        db = MagicMock()
        db.__enter__ = MagicMock(return_value=db)
        db.__exit__ = MagicMock(return_value=False)
        q = MagicMock()
        q.filter.return_value = q
        q.count.return_value = 0
        q.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
        db.query.return_value = q
        return db

    @pytest.mark.asyncio
    async def test_status_filter(self, mobile_api):
        """branch [839,840]: status filter applied."""
        db = self._mock_db()
        with patch("app.db.session.get_db", return_value=db):
            result = await mobile_api.mobile_service_bridge_requests(
                request=MagicMock(),
                status="pending",
                source_instance_id=None,
                request_type=None,
                page=1,
                per_page=20,
                user=mobile_user(),
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_source_instance_id_filter(self, mobile_api):
        """branch [841,842]: source_instance_id filter applied."""
        db = self._mock_db()
        with patch("app.db.session.get_db", return_value=db):
            result = await mobile_api.mobile_service_bridge_requests(
                request=MagicMock(),
                status=None,
                source_instance_id="inst-001",
                request_type=None,
                page=1,
                per_page=20,
                user=mobile_user(),
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_request_type_filter(self, mobile_api):
        """branch [843,844]: request_type filter applied."""
        db = self._mock_db()
        with patch("app.db.session.get_db", return_value=db):
            result = await mobile_api.mobile_service_bridge_requests(
                request=MagicMock(),
                status=None,
                source_instance_id=None,
                request_type="mobile_ai_customer_service",
                page=1,
                per_page=20,
                user=mobile_user(),
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_unauthorized(self, mobile_api):
        """branch [829,830]: user is None → 401."""
        result = await mobile_api.mobile_service_bridge_requests(
            request=MagicMock(),
            status=None,
            source_instance_id=None,
            request_type=None,
            page=1,
            per_page=20,
            user=None,
        )
        assert result.status_code == 401


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileServiceBridgeRequestRespond:
    @pytest.mark.asyncio
    async def test_invalid_request_id(self, mobile_api):
        """branch [863,864]: request_id <= 0 → 400."""
        body = SimpleNamespace(status="resolved", response="ok", responded_by="admin")
        result = await mobile_api.mobile_service_bridge_request_respond(
            request=Request({"type": "http", "headers": []}), request_id=0, body=body, user=mobile_user()
        )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_invalid_status(self, mobile_api):
        """branch [868,873]: status not in valid list → 400."""
        body = SimpleNamespace(status="bogus_status", response="ok", responded_by="admin")
        result = await mobile_api.mobile_service_bridge_request_respond(
            request=Request({"type": "http", "headers": []}), request_id=1, body=body, user=mobile_user()
        )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_user_none(self, mobile_api):
        """branch [873,874]: user is None → 401."""
        body = SimpleNamespace(status="resolved", response="ok", responded_by="admin")
        result = await mobile_api.mobile_service_bridge_request_respond(
            request=Request({"type": "http", "headers": []}), request_id=1, body=body, user=None
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_request_not_found(self, mobile_api):
        """branch [884,885]: db query returns None → 404."""
        body = SimpleNamespace(status="resolved", response="ok", responded_by="admin")
        mock_db = context_db(MagicMock())
        mock_db.query.return_value.filter.return_value.first.return_value = None

        with patch("app.db.session.get_db", return_value=mock_db):
            result = await mobile_api.mobile_service_bridge_request_respond(
                request=Request({"type": "http", "headers": []}),
                request_id=99,
                body=body,
                user=mobile_user(),
            )
        assert result.status_code == 404

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        """branch [873,877]: RECOVERABLE_ERRORS → 500."""
        body = SimpleNamespace(status="resolved", response="ok", responded_by="admin")
        err_class = list(mobile_api.RECOVERABLE_ERRORS)[0] if mobile_api.RECOVERABLE_ERRORS else Exception

        with patch("app.db.session.get_db", side_effect=err_class("DB gone")):
            result = await mobile_api.mobile_service_bridge_request_respond(
                request=Request({"type": "http", "headers": []}),
                request_id=1,
                body=body,
                user=mobile_user(),
            )
        assert result.status_code == 500


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileRelayDesktops:
    @pytest.mark.asyncio
    async def test_uid_zero_unauthorized(self, mobile_api):
        """branch [1002,1003]: uid <= 0 → 401."""
        with patch.object(mobile_api, "_mobile_user_identity", return_value=(0, "")):
            result = await mobile_api.mobile_relay_desktops(
                request=Request({"type": "http", "headers": []}), user=mobile_user(uid=0)
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        """branch [1002,1007]: uid > 0 → list desktops."""
        with (
            patch.object(mobile_api, "_mobile_user_identity", return_value=(5, "u5")),
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
        ):
            svc_cls.return_value.list_presence_desktops.return_value = []
            result = await mobile_api.mobile_relay_desktops(
                request=Request({"type": "http", "headers": []}), user=mobile_user(uid=5)
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        """branch [1010,1011]: RECOVERABLE_ERRORS → 500."""
        err_class = list(mobile_api.RECOVERABLE_ERRORS)[0] if mobile_api.RECOVERABLE_ERRORS else Exception

        with (
            patch.object(mobile_api, "_mobile_user_identity", return_value=(5, "u5")),
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
        ):
            svc_cls.return_value.list_presence_desktops.side_effect = err_class("fail")
            result = await mobile_api.mobile_relay_desktops(
                request=Request({"type": "http", "headers": []}), user=mobile_user(uid=5)
            )
        assert result.status_code == 500


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileRelayCreateTask:
    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1021,1022]: uid <= 0 → 401."""
        body = SimpleNamespace(relay_id="r1", kind="test", payload={})
        with patch.object(mobile_api, "_mobile_user_identity", return_value=(0, "")):
            result = await mobile_api.mobile_relay_create_task(
                body=body, request=Request({"type": "http", "headers": []}), user=mobile_user(uid=0)
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_task_not_found(self, mobile_api, mobile_admin):
        """branch [1035,1036]: task is None → 404."""
        body = SimpleNamespace(relay_id="r1", kind="test", payload={"a": 1})
        with (
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
        ):
            svc_cls.return_value.create_task.return_value = None
            result = await mobile_api.mobile_relay_create_task(
                body=body, request=mobile_admin.request, user=mobile_user(uid=5)
            )
        assert result.status_code == 404


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileRelayTaskStatus:
    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1052,1053]: uid <= 0 → 401."""
        with patch.object(mobile_api, "_mobile_user_identity", return_value=(0, "")):
            result = await mobile_api.mobile_relay_task_status(
                task_id="t1", request=Request({"type": "http", "headers": []}), user=mobile_user(uid=0)
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_task_not_found(self, mobile_api, mobile_admin):
        """branch [1058,1059]: task not found → 404."""
        with (
            patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls,
        ):
            svc_cls.return_value.get_task.return_value = None
            result = await mobile_api.mobile_relay_task_status(
                task_id="t1", request=mobile_admin.request, user=mobile_user(uid=5)
            )
        assert result.status_code == 404


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileRelayDesktopPoll:
    @pytest.mark.asyncio
    async def test_data_none_returns_404(self, mobile_api):
        """branch [1074,1075]: poll returns None → 404."""
        body = SimpleNamespace(relay_id="r1", desktop_token="tok", max_tasks=5)
        with patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls:
            svc_cls.return_value.poll_desktop.return_value = None
            result = await mobile_api.mobile_relay_desktop_poll(body=body)
        assert result.status_code == 404


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileRelayDesktopComplete:
    @pytest.mark.asyncio
    async def test_task_none_returns_404(self, mobile_api):
        """branch [1098,1099]: task None → 404."""
        body = SimpleNamespace(relay_id="r1", desktop_token="tok", status="done", result={})
        with patch("app.fastapi_routes.mobile_api_extensions.MobileRelayService") as svc_cls:
            svc_cls.return_value.complete_desktop_task.return_value = None
            result = await mobile_api.mobile_relay_desktop_complete(task_id="t1", body=body)
        assert result.status_code == 404
