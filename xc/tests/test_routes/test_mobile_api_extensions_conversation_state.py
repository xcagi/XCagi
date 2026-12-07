"""Conversation and group flags, read state and deletion."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from starlette.requests import Request

from tests.fixtures.mobile_routes import (
    group_actor,
    mobile_user,
    recoverable_error,
)
from tests.fixtures.mobile_routes import (
    mobile_api as mobile_api,
)
from tests.fixtures.mobile_routes import (
    offline_circle_reports as offline_circle_reports,
)


class TestConversationStateUid:
    def test_uid_positive(self, mobile_api):
        assert mobile_api._conversation_state_uid(mobile_user(uid=5)) == 5

    def test_uid_zero(self, mobile_api):
        assert mobile_api._conversation_state_uid(mobile_user(uid=0)) == 0

    def test_uid_none(self, mobile_api):
        u = MagicMock()
        u.id = None
        assert mobile_api._conversation_state_uid(u) == 0

    def test_uid_negative(self, mobile_api):
        u = MagicMock()
        u.id = -1
        assert mobile_api._conversation_state_uid(u) == 0


class TestMobileGroupMode:
    def test_admin_account_kind(self, mobile_api):
        """branch: account_kind is 'admin' → 'admin'."""
        req = MagicMock()
        with patch.object(mobile_api, "_mobile_session_meta", return_value={"account_kind": "admin"}):
            assert mobile_api._mobile_group_mode(req) == "admin"

    def test_enterprise_account_kind(self, mobile_api):
        """branch: account_kind is not 'admin' → 'enterprise'."""
        req = MagicMock()
        with patch.object(mobile_api, "_mobile_session_meta", return_value={"account_kind": "enterprise"}):
            assert mobile_api._mobile_group_mode(req) == "enterprise"

    def test_empty_account_kind(self, mobile_api):
        """branch: account_kind is empty → 'enterprise'."""
        req = MagicMock()
        with patch.object(mobile_api, "_mobile_session_meta", return_value={"account_kind": ""}):
            assert mobile_api._mobile_group_mode(req) == "enterprise"

    def test_none_meta(self, mobile_api):
        """branch: meta is None → 'enterprise'."""
        req = MagicMock()
        with patch.object(mobile_api, "_mobile_session_meta", return_value=None):
            assert mobile_api._mobile_group_mode(req) == "enterprise"

    def test_admin_uppercase(self, mobile_api):
        """branch: account_kind is 'ADMIN' → 'admin'."""
        req = MagicMock()
        with patch.object(mobile_api, "_mobile_session_meta", return_value={"account_kind": "ADMIN"}):
            assert mobile_api._mobile_group_mode(req) == "admin"


class TestMobileConversationTogglePin:
    @pytest.mark.asyncio
    async def test_uid_zero_returns_401(self, mobile_api):
        result = await mobile_api.mobile_conversation_toggle_pin(
            request=Request({"type": "http", "headers": []}),
            conversation_id="c1",
            user=mobile_user(uid=0),
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.toggle_pinned.return_value = {"pinned": True}
            result = await mobile_api.mobile_conversation_toggle_pin(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.toggle_pinned.side_effect = err_class("fail")
            result = await mobile_api.mobile_conversation_toggle_pin(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result.status_code == 500


class TestMobileConversationMarkUnread:
    @pytest.mark.asyncio
    async def test_uid_zero_returns_401(self, mobile_api):
        result = await mobile_api.mobile_conversation_mark_unread(
            request=Request({"type": "http", "headers": []}),
            conversation_id="c1",
            user=mobile_user(uid=0),
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.mark_unread.return_value = {"unread": True}
            result = await mobile_api.mobile_conversation_mark_unread(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.mark_unread.side_effect = err_class("fail")
            result = await mobile_api.mobile_conversation_mark_unread(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result.status_code == 500


class TestMobileConversationMarkRead:
    @pytest.mark.asyncio
    async def test_uid_zero_returns_401(self, mobile_api):
        result = await mobile_api.mobile_conversation_mark_read(
            request=Request({"type": "http", "headers": []}),
            conversation_id="c1",
            user=mobile_user(uid=0),
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.mark_read.return_value = {"read": True}
            result = await mobile_api.mobile_conversation_mark_read(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.mark_read.side_effect = err_class("fail")
            result = await mobile_api.mobile_conversation_mark_read(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result.status_code == 500


class TestMobileConversationToggleFollowed:
    @pytest.mark.asyncio
    async def test_uid_zero_returns_401(self, mobile_api):
        result = await mobile_api.mobile_conversation_toggle_followed(
            request=Request({"type": "http", "headers": []}),
            conversation_id="c1",
            user=mobile_user(uid=0),
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.toggle_followed.return_value = {"followed": True}
            result = await mobile_api.mobile_conversation_toggle_followed(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.toggle_followed.side_effect = err_class("fail")
            result = await mobile_api.mobile_conversation_toggle_followed(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result.status_code == 500


class TestMobileConversationToggleHidden:
    @pytest.mark.asyncio
    async def test_uid_zero_returns_401(self, mobile_api):
        result = await mobile_api.mobile_conversation_toggle_hidden(
            request=Request({"type": "http", "headers": []}),
            conversation_id="c1",
            user=mobile_user(uid=0),
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.toggle_hidden.return_value = {"hidden": True}
            result = await mobile_api.mobile_conversation_toggle_hidden(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.toggle_hidden.side_effect = err_class("fail")
            result = await mobile_api.mobile_conversation_toggle_hidden(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result.status_code == 500


class TestMobileConversationDelete:
    @pytest.mark.asyncio
    async def test_uid_zero_returns_401(self, mobile_api):
        result = await mobile_api.mobile_conversation_delete(
            request=Request({"type": "http", "headers": []}),
            conversation_id="c1",
            user=mobile_user(uid=0),
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.delete.return_value = {"deleted": True}
            result = await mobile_api.mobile_conversation_delete(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with patch(
            "app.application.conversation_state_service.ConversationStateService"
        ) as svc_cls:
            svc_cls.return_value.delete.side_effect = err_class("fail")
            result = await mobile_api.mobile_conversation_delete(
                request=Request({"type": "http", "headers": []}),
                conversation_id="c1",
                user=mobile_user(uid=5),
            )
        assert result.status_code == 500


class TestMobileAiGroupTogglePin:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_toggle_pin(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_toggle_pin(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.toggle_pinned.side_effect = ValueError("bad")
            result = await mobile_api.mobile_ai_group_toggle_pin(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.toggle_pinned.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_group_toggle_pin(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 500

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.toggle_pinned.return_value = {"pinned": True}
            result = await mobile_api.mobile_ai_group_toggle_pin(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result is not None


class TestMobileAiGroupMarkUnread:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_mark_unread(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_mark_unread(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.mark_unread.side_effect = ValueError("bad")
            result = await mobile_api.mobile_ai_group_mark_unread(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.mark_unread.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_group_mark_unread(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 500

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.mark_unread.return_value = {"unread": True}
            result = await mobile_api.mobile_ai_group_mark_unread(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result is not None


class TestMobileAiGroupMarkRead:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_mark_read(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_mark_read(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.mark_read.side_effect = ValueError("bad")
            result = await mobile_api.mobile_ai_group_mark_read(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.mark_read.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_group_mark_read(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 500

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.mark_read.return_value = {"read": True}
            result = await mobile_api.mobile_ai_group_mark_read(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result is not None


class TestMobileAiGroupToggleFollowed:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_toggle_followed(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_toggle_followed(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.toggle_followed.side_effect = ValueError("bad")
            result = await mobile_api.mobile_ai_group_toggle_followed(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.toggle_followed.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_group_toggle_followed(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 500

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.toggle_followed.return_value = {"followed": True}
            result = await mobile_api.mobile_ai_group_toggle_followed(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result is not None


class TestMobileAiGroupToggleHidden:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_toggle_hidden(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_toggle_hidden(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.toggle_hidden.side_effect = ValueError("bad")
            result = await mobile_api.mobile_ai_group_toggle_hidden(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.toggle_hidden.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_group_toggle_hidden(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 500

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.toggle_hidden.return_value = {"hidden": True}
            result = await mobile_api.mobile_ai_group_toggle_hidden(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result is not None


class TestMobileAiGroupDelete:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_delete(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_delete(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.delete_group.side_effect = ValueError("bad")
            result = await mobile_api.mobile_ai_group_delete(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.delete_group.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_group_delete(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result.status_code == 500

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.delete_group.return_value = {"deleted": True}
            result = await mobile_api.mobile_ai_group_delete(
                request=MagicMock(), group_id="g1", user=mobile_user()
            )
        assert result is not None


@pytest.mark.usefixtures("offline_circle_reports")
class TestAiConversationChanges:
    def test_uid_zero_returns_empty(self, mobile_api):
        """branch [292,293]: uid <= 0 → []."""
        u = MagicMock()
        u.id = 0
        result = mobile_api._ai_conversation_changes(u, limit=10)
        assert result == []

    def test_database_error_reaches_pull_route(self, mobile_api):
        u = mobile_user(uid=5)

        with patch("app.db.session.get_db", side_effect=OSError("db gone")):
            with pytest.raises(OSError, match="db gone"):
                mobile_api._ai_conversation_changes(u, limit=10)
