"""Customer support request storage, messages and polling."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import BackgroundTasks

from tests.fixtures.mobile_routes import (
    context_db,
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


class TestPersistMobileCsRequest:
    def test_success_returns_row_id(self, mobile_api):
        """branch: successful persist → (row_id, True, '')."""
        mock_db = context_db(MagicMock())

        class FakeServiceRequest:
            __table__ = MagicMock()

            def __init__(self, **kwargs):
                self.id = 42
                self.kwargs = kwargs

        with (
            patch("app.db.session.get_db", return_value=mock_db),
            patch("app.db.models.service_request.ServiceRequest", FakeServiceRequest),
        ):
            result = mobile_api._persist_mobile_cs_request(
                user=mobile_user(),
                message_id="msg1",
                msg_body="hello",
                reply="reply",
                backend="cs",
                employee_result={"ok": True},
            )
        assert result == (42, True, "")

    def test_operational_error_returns_zero(self, mobile_api):
        """branch: OPERATIONAL_ERRORS → (0, False, error_msg)."""
        with patch("app.db.session.get_db", side_effect=ValueError("db gone")):
            result = mobile_api._persist_mobile_cs_request(
                user=mobile_user(),
                message_id="msg1",
                msg_body="hello",
                reply="reply",
                backend="cs",
                employee_result={},
            )
        assert result[0] == 0
        assert result[1] is False
        assert result[2] == "服务请求保存失败"
        assert "db gone" not in result[2]


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestGetCsInfo:
    @pytest.mark.asyncio
    async def test_unauthorized_returns_401(self, mobile_api):
        mock_request = MagicMock()
        result = await mobile_api.get_cs_info(request=mock_request, user=None)
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_authorized_returns_demo_data(self, mobile_api):
        mock_request = MagicMock()
        result = await mobile_api.get_cs_info(request=mock_request, user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)
        if hasattr(result, "body"):
            import json

            data = json.loads(result.body)
        else:
            data = result
        # /cs 是企业专属客服真实 IM 通道,非小C;cs_name 取 SSOT 专属客服标签
        assert data.get("data", {}).get("cs_available") is True
        assert data.get("data", {}).get("cs_name") == "企业专属客服"
        assert data.get("data", {}).get("cs_online") is True
        assert data.get("data", {}).get("cs_avatar") is None


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestPostCsMessage:
    @pytest.mark.asyncio
    async def test_unauthorized_returns_401(self, mobile_api):
        mock_request = MagicMock()
        result = await mobile_api.post_cs_message(
            request=mock_request,
            body={"body": "hello"},
            background_tasks=BackgroundTasks(),
            user=None,
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_authorized_returns_message_id(self, mobile_api):
        mock_request = MagicMock()
        mock_db = MagicMock()
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_svc = MagicMock()
        mock_svc._ensure_enterprise_dedicated_cs_user.return_value = SimpleNamespace(id=99)
        mock_svc.get_or_create_direct.return_value = {"id": 7}
        mock_svc.send_message.return_value = {
            "message": {"id": 42, "created_at": "2026-06-29T00:00:00Z"}
        }
        with (
            patch("app.db.session.get_db", return_value=mock_db),
            patch("app.application.im_app_service.ImApplicationService", return_value=mock_svc),
        ):
            result = await mobile_api.post_cs_message(
                request=mock_request,
                body={"body": "hello world"},
                background_tasks=BackgroundTasks(),
                user=enterprise_user(),
            )
        assert hasattr(result, "body") or isinstance(result, dict)
        if hasattr(result, "body"):
            import json

            data = json.loads(result.body)
        else:
            data = result
        msg_id = data.get("data", {}).get("message_id", "")
        assert msg_id == "42"
        assert data.get("data", {}).get("backend") == "enterprise-cs"
        assert "timestamp" in data.get("data", {})

    @pytest.mark.asyncio
    async def test_authorized_empty_body(self, mobile_api):
        mock_request = MagicMock()
        result = await mobile_api.post_cs_message(
            request=mock_request,
            body={},
            background_tasks=BackgroundTasks(),
            user=enterprise_user(),
        )
        # 空消息体应返回 400
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_authorized_body_with_extra_fields(self, mobile_api):
        mock_request = MagicMock()
        result = await mobile_api.post_cs_message(
            request=mock_request,
            body={"body": "msg", "extra": "ignored", "type": "text"},
            background_tasks=BackgroundTasks(),
            user=enterprise_user(),
        )
        assert hasattr(result, "body") or isinstance(result, dict)


@pytest.mark.usefixtures("local_mobile_upstreams")
class TestGetCsMessages:
    @pytest.fixture(autouse=True)
    def _isolate_db(self):
        """Mock get_db 返回空 session，避免前序测试持久化 ServiceRequest 污染。"""
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.filter.return_value.order_by.return_value.limit.return_value.all.return_value = []
        mock_db.get_bind.return_value = MagicMock()
        with patch("app.db.session.get_db") as mock_get_db:
            mock_get_db.return_value.__enter__ = MagicMock(return_value=mock_db)
            mock_get_db.return_value.__exit__ = MagicMock(return_value=False)
            yield

    @pytest.mark.asyncio
    async def test_unauthorized_returns_401(self, mobile_api):
        mock_request = MagicMock()
        result = await mobile_api.get_cs_messages(request=mock_request, user=None)
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_authorized_returns_empty_list(self, mobile_api):
        mock_request = MagicMock()
        result = await mobile_api.get_cs_messages(request=mock_request, user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)
        if hasattr(result, "body"):
            import json

            data = json.loads(result.body)
        else:
            data = result
        assert data.get("data", {}).get("messages") == []

    @pytest.mark.asyncio
    async def test_authorized_with_since_param(self, mobile_api):
        mock_request = MagicMock()
        result = await mobile_api.get_cs_messages(
            request=mock_request, since="2026-01-01T00:00:00", user=enterprise_user()
        )
        assert hasattr(result, "body") or isinstance(result, dict)
        if hasattr(result, "body"):
            import json

            data = json.loads(result.body)
        else:
            data = result
        assert data.get("data", {}).get("messages") == []

    @pytest.mark.asyncio
    async def test_authorized_with_none_since(self, mobile_api):
        mock_request = MagicMock()
        result = await mobile_api.get_cs_messages(request=mock_request, since=None, user=enterprise_user())
        assert hasattr(result, "body") or isinstance(result, dict)
