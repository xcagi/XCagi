"""Group membership, messages and invitations."""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.requests import Request

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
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


def admin_request(role="admin"):
    """Minimal Request-like object for admin checks."""
    req = MagicMock()
    req.headers = {}
    return req


class TestMobileAiGroupsListSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.list_groups.return_value = []
            result = await mobile_api.mobile_ai_groups_list(request=MagicMock(), user=mobile_user())
        assert result is not None


    @pytest.mark.asyncio
    async def test_blocked_list_keeps_event_loop_available(self, mobile_api):
        entered = threading.Event()
        release = threading.Event()
        event_loop_thread = threading.get_ident()

        def list_groups(*, user_id):
            assert user_id == 5
            assert threading.get_ident() != event_loop_thread
            entered.set()
            assert release.wait(timeout=5)
            return [{"id": "existing"}]

        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as service:
            service.return_value.list_groups.side_effect = list_groups
            listing = asyncio.create_task(
                mobile_api.mobile_ai_groups_list(request=MagicMock(), user=mobile_user())
            )
            try:
                assert await asyncio.to_thread(entered.wait, 2)
                assert not listing.done()
            finally:
                release.set()
            result = await listing
        assert result["data"]["groups"] == [{"id": "existing"}]


class TestMobileAiGroupsCreateSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.create_group.return_value = {"id": "g1"}
            result = await mobile_api.mobile_ai_groups_create(
                request=MagicMock(), body=SimpleNamespace(name="g1"), user=mobile_user()
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.create_group.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_groups_create(
                request=MagicMock(), body=SimpleNamespace(name="g1"), user=mobile_user()
            )
        assert result.status_code == 500


class TestMobileAiGroupMessagesSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.get_messages.return_value = []
            result = await mobile_api.mobile_ai_group_messages(
                request=MagicMock(), group_id="g1", limit=100, user=mobile_user()
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.get_messages.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_group_messages(
                request=MagicMock(), group_id="g1", limit=100, user=mobile_user()
            )
        assert result.status_code == 500


class TestMobileAiGroupPostSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api, trusted_actor):
        actor = trusted_actor(user_id=5)
        body = SimpleNamespace(
            message="hi", sender_name="me", mentions=[], dispatch=True, branch_context=None
        )
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.post_message = AsyncMock(return_value={"ok": True})
            result = await mobile_api.mobile_ai_group_post(
                request=actor.request, group_id="g1", body=body, user=mobile_user(5)
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_success_passes_branch_context(self, mobile_api, trusted_actor):
        actor = trusted_actor(user_id=5)
        body = SimpleNamespace(
            message="fix it",
            sender_name="me",
            mentions=[],
            dispatch=True,
            branch_context="origin/feature/mobile-branch",
            branch="",
            context={},
        )
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.post_message = AsyncMock(return_value={"ok": True})
            result = await mobile_api.mobile_ai_group_post(
                request=actor.request, group_id="g1", body=body, user=mobile_user(5)
            )
        assert result is not None
        assert svc_cls.return_value.post_message.await_args.kwargs["branch_context"] == (
            "feature/mobile-branch"
        )

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api, trusted_actor):
        actor = trusted_actor(user_id=5)
        body = SimpleNamespace(
            message="hi", sender_name=None, mentions=[], dispatch=True, branch_context=None
        )
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.post_message = AsyncMock(side_effect=ValueError("bad"))
            result = await mobile_api.mobile_ai_group_post(
                request=actor.request, group_id="g1", body=body, user=mobile_user(5)
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api, trusted_actor):
        actor = trusted_actor(user_id=5)
        err_class = recoverable_error(mobile_api)
        body = SimpleNamespace(
            message="hi", sender_name=None, mentions=[], dispatch=True, branch_context=None
        )
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.post_message = AsyncMock(side_effect=err_class("fail"))
            result = await mobile_api.mobile_ai_group_post(
                request=actor.request, group_id="g1", body=body, user=mobile_user(5)
            )
        assert result.status_code == 500


class TestMobileAiGroupAddMemberSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        body = SimpleNamespace(
            employee_id="e1", mod_id="m1", name="Alice", avatar=None, summary=None
        )
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.add_member.return_value = {"id": "g1"}
            result = await mobile_api.mobile_ai_group_add_member(
                request=MagicMock(), group_id="g1", body=body, user=mobile_user()
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        body = SimpleNamespace(
            employee_id="e1", mod_id="m1", name="Alice", avatar=None, summary=None
        )
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.add_member.side_effect = ValueError("bad")
            result = await mobile_api.mobile_ai_group_add_member(
                request=MagicMock(), group_id="g1", body=body, user=mobile_user()
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        body = SimpleNamespace(
            employee_id="e1", mod_id="m1", name="Alice", avatar=None, summary=None
        )
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.add_member.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_group_add_member(
                request=MagicMock(), group_id="g1", body=body, user=mobile_user()
            )
        assert result.status_code == 500


class TestMobileAiGroupRemoveMemberSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.remove_member.return_value = {"id": "g1"}
            result = await mobile_api.mobile_ai_group_remove_member(
                request=MagicMock(), group_id="g1", employee_id="e1", user=mobile_user()
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.remove_member.side_effect = ValueError("bad")
            result = await mobile_api.mobile_ai_group_remove_member(
                request=MagicMock(), group_id="g1", employee_id="e1", user=mobile_user()
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.remove_member.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_group_remove_member(
                request=MagicMock(), group_id="g1", employee_id="e1", user=mobile_user()
            )
        assert result.status_code == 500


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiGroupsList:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1311,1312]: err from _require_mobile_admin_or_enterprise."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_groups_list(request=MagicMock(), user=mobile_user())
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1314,1315]: uid <= 0 → 401."""
        with group_actor(0):
            result = await mobile_api.mobile_ai_groups_list(request=MagicMock(), user=mobile_user())
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        """branch [1321,1322]: RECOVERABLE_ERRORS → 500."""
        err_class = list(mobile_api.RECOVERABLE_ERRORS)[0] if mobile_api.RECOVERABLE_ERRORS else Exception
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.list_groups.side_effect = err_class("fail")
            result = await mobile_api.mobile_ai_groups_list(request=MagicMock(), user=mobile_user())
        assert result.status_code == 500


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiGroupsCreate:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1334,1335]: err not None."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_groups_create(
                request=MagicMock(), body=SimpleNamespace(name="g1"), user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1337,1338]: uid <= 0 → 401."""
        with group_actor(0):
            result = await mobile_api.mobile_ai_groups_create(
                request=MagicMock(), body=SimpleNamespace(name="g1"), user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        """branch [1344,1345]: ValueError → 400."""
        with group_actor(5), patch.object(mobile_api, "AiGroupChatService") as svc_cls:
            svc_cls.return_value.create_group.side_effect = ValueError("dup")
            result = await mobile_api.mobile_ai_groups_create(
                request=MagicMock(), body=SimpleNamespace(name="g1"), user=mobile_user()
            )
        assert result.status_code == 400


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiGroupMessages:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1364,1365]: err not None."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_messages(
                request=MagicMock(), group_id="g1", limit=100, user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1367,1368]: uid <= 0 → 401."""
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_messages(
                request=MagicMock(), group_id="g1", limit=100, user=mobile_user()
            )
        assert result.status_code == 401


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiGroupPost:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1387,1388]: err not None."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        body = SimpleNamespace(message="hi", sender_name=None, mentions=[])
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_post(
                request=MagicMock(), group_id="g1", body=body, user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1390,1391]: uid <= 0 → 401."""
        body = SimpleNamespace(message="hi", sender_name=None, mentions=[])
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_post(
                request=Request({"type": "http", "headers": []}),
                group_id="g1",
                body=body,
                user=mobile_user(),
            )
        assert result.status_code == 401


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiGroupAddMember:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1420,1421]: err not None."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        body = SimpleNamespace(
            employee_id="e1", mod_id="m1", name="Alice", avatar=None, summary=None
        )
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_add_member(
                request=MagicMock(), group_id="g1", body=body, user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1423,1424]: uid <= 0 → 401."""
        body = SimpleNamespace(
            employee_id="e1", mod_id="m1", name="Alice", avatar=None, summary=None
        )
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_add_member(
                request=MagicMock(), group_id="g1", body=body, user=mobile_user()
            )
        assert result.status_code == 401


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiGroupRemoveMember:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1457,1458]: err not None."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin_or_enterprise",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_ai_group_remove_member(
                request=MagicMock(), group_id="g1", employee_id="e1", user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1460,1461]: uid <= 0 → 401."""
        with group_actor(0):
            result = await mobile_api.mobile_ai_group_remove_member(
                request=MagicMock(), group_id="g1", employee_id="e1", user=mobile_user()
            )
        assert result.status_code == 401


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiGroupCandidates:
    @pytest.mark.asyncio
    async def test_returns_super_employee_candidates(self, mobile_api):
        request = admin_request()
        candidates = [
            {
                "employee_id": "codex-super-employee",
                "mod_id": "super",
                "name": "超级员工-Codex",
                "is_super": True,
            }
        ]
        svc = MagicMock()
        svc.list_member_candidates.return_value = candidates

        with (
            patch.object(mobile_api, "_require_mobile_admin_or_enterprise", return_value=(None, None)),
            patch.object(mobile_api, "_mobile_group_uid", return_value=1),
            patch.object(mobile_api, "_mobile_group_mode", return_value="admin"),
            patch.object(mobile_api, "AiGroupChatService", return_value=svc),
        ):
            result = await mobile_api.mobile_ai_group_candidates(request=request, user=mobile_user())

        assert result["success"] is True
        assert result["data"]["candidates"] == candidates
        assert result["data"]["items"] == candidates
        assert result["data"]["count"] == 1
