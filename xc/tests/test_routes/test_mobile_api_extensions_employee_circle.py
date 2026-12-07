"""Employee circle profiles, posts and interactions."""

from __future__ import annotations

from types import SimpleNamespace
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


class TestAiCircleUser:
    def test_user_with_display_name(self, mobile_api):
        """branch: user has display_name."""
        u = MagicMock()
        u.id = 1
        u.display_name = "Alice"
        u.wx_avatar_url = None
        uid, name, avatar = mobile_api._ai_circle_user(u)
        assert uid == 1
        assert name == "Alice"
        assert avatar is None

    def test_user_no_display_name_uses_username(self, mobile_api):
        """branch: no display_name → username."""
        u = MagicMock()
        u.id = 2
        u.display_name = ""
        u.username = "bob"
        u.wx_avatar_url = None
        uid, name, avatar = mobile_api._ai_circle_user(u)
        assert name == "bob"

    def test_user_no_display_name_no_username_uses_default(self, mobile_api):
        """branch: no display_name, no username → '企业成员'."""
        u = MagicMock()
        u.id = 3
        u.display_name = ""
        u.username = ""
        u.wx_avatar_url = None
        uid, name, avatar = mobile_api._ai_circle_user(u)
        assert name == "企业成员"

    def test_user_with_avatar(self, mobile_api):
        """branch: user has wx_avatar_url."""
        u = MagicMock()
        u.id = 4
        u.display_name = "Carol"
        u.wx_avatar_url = "http://x/avatar.png"
        uid, name, avatar = mobile_api._ai_circle_user(u)
        assert avatar == "http://x/avatar.png"

    def test_user_id_zero(self, mobile_api):
        """branch: user.id is 0 → uid 0."""
        u = MagicMock()
        u.id = 0
        u.display_name = "Zero"
        u.wx_avatar_url = None
        uid, name, avatar = mobile_api._ai_circle_user(u)
        assert uid == 0

    def test_user_id_none_defaults_zero(self, mobile_api):
        """branch: user.id is None → uid 0."""
        u = MagicMock()
        u.id = None
        u.display_name = "None"
        u.wx_avatar_url = None
        uid, _, _ = mobile_api._ai_circle_user(u)
        assert uid == 0


class TestMobileAiCirclePostsBranchCov:
    @pytest.fixture
    def report_sync(self, monkeypatch):
        sync = AsyncMock(return_value={})
        monkeypatch.setattr("app.domain.app_pure.employee_circle_sync.sync_modstore_reports", sync)
        return sync

    @pytest.mark.asyncio
    async def test_success_without_profile_match(self, mobile_api, report_sync):
        """branch: post has employee_id but no matching profile."""
        post = {"employee_id": "unknown", "author_name": "default", "author_avatar": None}
        with (
            patch("app.application.ai_circle_service.list_posts", return_value=[post]),
            patch.object(mobile_api, "_ai_circle_employee_profiles", return_value={}),
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "user", None)),
        ):
            result = await mobile_api.mobile_ai_circle_posts(limit=50, user=mobile_user())
        assert result is not None
        report_sync.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_success_with_profile_match_and_avatar(self, mobile_api, report_sync):
        """branch: profile found, avatar set on post."""
        post = {"employee_id": "emp1", "author_name": "default", "author_avatar": None}
        profiles = {"emp1": {"name": "Alice", "avatar": "http://x/a.png"}}
        with (
            patch("app.application.ai_circle_service.list_posts", return_value=[post]),
            patch.object(mobile_api, "_ai_circle_employee_profiles", return_value=profiles),
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "user", None)),
        ):
            result = await mobile_api.mobile_ai_circle_posts(limit=50, user=mobile_user())
        assert result is not None
        report_sync.assert_awaited_once()


class TestMobileAiCircleCreatePostSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        body = SimpleNamespace(body="hello")
        with (
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "Bob", None)),
            patch("app.application.ai_circle_service.create_user_post", return_value=42),
        ):
            result = await mobile_api.mobile_ai_circle_create_post(body=body, user=mobile_user())
        assert result is not None


class TestMobileAiCircleToggleLikeSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with (
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "u", None)),
            patch("app.application.ai_circle_service.toggle_like", return_value=True),
        ):
            result = await mobile_api.mobile_ai_circle_toggle_like(post_id=1, user=mobile_user())
        assert result is not None


class TestMobileAiCircleAddCommentSuccess:
    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        body = SimpleNamespace(body="comment")
        with (
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "u", None)),
            patch("app.application.ai_circle_service.add_comment", return_value=99),
        ):
            result = await mobile_api.mobile_ai_circle_add_comment(post_id=1, body=body, user=mobile_user())
        assert result is not None


@pytest.mark.usefixtures("offline_circle_reports")
class TestAiCircleEmployeeProfiles:
    def test_empty_mods_returns_empty(self, mobile_api):
        with patch.object(mobile_api, "_mobile_mod_items", return_value=[]):
            result = mobile_api._ai_circle_employee_profiles()
        assert result == {}

    def test_mod_with_no_workflow_employees(self, mobile_api):
        """branch [114,130]: loop body executes but inner loop is empty."""
        mod = {"id": "mod1", "avatar_url": "http://x/a.png", "workflow_employees": []}
        with patch.object(mobile_api, "_mobile_mod_items", return_value=[mod]):
            result = mobile_api._ai_circle_employee_profiles()
        assert result == {}

    def test_mod_with_non_dict_employee(self, mobile_api):
        """branch [117,118]: employee not a dict — continue."""
        mod = {
            "id": "mod1",
            "avatar_url": "",
            "workflow_employees": ["not-a-dict"],
        }
        with patch.object(mobile_api, "_mobile_mod_items", return_value=[mod]):
            result = mobile_api._ai_circle_employee_profiles()
        assert result == {}

    def test_mod_with_employee_missing_id(self, mobile_api):
        """branch [120,121]: employee_id empty — continue."""
        mod = {
            "id": "mod1",
            "avatar_url": "",
            "workflow_employees": [{"id": "", "label": "Bob"}],
        }
        with patch.object(mobile_api, "_mobile_mod_items", return_value=[mod]):
            result = mobile_api._ai_circle_employee_profiles()
        assert result == {}

    def test_mod_with_valid_employee(self, mobile_api):
        """branches [116,117],[117,119],[120,122]: valid employee recorded."""
        mod = {
            "id": "mod1",
            "avatar_url": "http://x/a.png",
            "workflow_employees": [
                {"id": "emp1", "label": "Alice", "market_avatar": "http://x/emp.png"},
            ],
        }
        with patch.object(mobile_api, "_mobile_mod_items", return_value=[mod]):
            result = mobile_api._ai_circle_employee_profiles()
        assert "emp1" in result
        assert result["emp1"]["name"] == "Alice"


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiCirclePosts:
    @pytest.mark.asyncio
    async def test_user_none(self, mobile_api):
        """branch [1488,1489]: user is None → 401."""
        result = await mobile_api.mobile_ai_circle_posts(limit=50, user=None)
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_profile_match(self, mobile_api):
        """branch [1499,1500]: profile found for employee_id."""
        post = {"employee_id": "emp1", "author_name": "default", "author_avatar": None}
        profiles = {"emp1": {"name": "Alice", "avatar": "http://x/a.png"}}
        with (
            patch("app.application.ai_circle_service.list_posts", return_value=[post]),
            patch.object(mobile_api, "_ai_circle_employee_profiles", return_value=profiles),
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "user", None)),
        ):
            result = await mobile_api.mobile_ai_circle_posts(limit=50, user=mobile_user())
        assert result is not None


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiCircleCreatePost:
    @pytest.mark.asyncio
    async def test_user_none(self, mobile_api):
        """branch [1510,1511]: user is None → 401."""
        body = SimpleNamespace(body="hello")
        result = await mobile_api.mobile_ai_circle_create_post(body=body, user=None)
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        """branch [1520,1521]: ValueError → 400."""
        body = SimpleNamespace(body="hello")
        with (
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "Bob", None)),
            patch(
                "app.application.ai_circle_service.create_user_post", side_effect=ValueError("bad")
            ),
        ):
            result = await mobile_api.mobile_ai_circle_create_post(body=body, user=mobile_user())
        assert result.status_code == 400


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiCircleToggleLike:
    @pytest.mark.asyncio
    async def test_user_none(self, mobile_api):
        """branch [1528,1529]: user is None → 401."""
        result = await mobile_api.mobile_ai_circle_toggle_like(post_id=1, user=None)
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_lookup_error(self, mobile_api):
        """branch [1538,1539]: LookupError → 404."""
        with (
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "u", None)),
            patch(
                "app.application.ai_circle_service.toggle_like",
                side_effect=LookupError("not found"),
            ),
        ):
            result = await mobile_api.mobile_ai_circle_toggle_like(post_id=99, user=mobile_user())
        assert result.status_code == 404


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAiCircleAddComment:
    @pytest.mark.asyncio
    async def test_user_none(self, mobile_api):
        """branch [1550,1551]: user is None → 401."""
        result = await mobile_api.mobile_ai_circle_add_comment(
            post_id=1, body=SimpleNamespace(body="hi"), user=None
        )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api):
        """branch [1563,1564]: ValueError → 400."""
        with (
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "u", None)),
            patch("app.application.ai_circle_service.add_comment", side_effect=ValueError("bad")),
        ):
            result = await mobile_api.mobile_ai_circle_add_comment(
                post_id=1, body=SimpleNamespace(body="hi"), user=mobile_user()
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_lookup_error(self, mobile_api):
        """branch [1566,1567]: LookupError → 404."""
        with (
            patch.object(mobile_api, "_ai_circle_user", return_value=(1, "u", None)),
            patch("app.application.ai_circle_service.add_comment", side_effect=LookupError("gone")),
        ):
            result = await mobile_api.mobile_ai_circle_add_comment(
                post_id=1, body=SimpleNamespace(body="hi"), user=mobile_user()
            )
        assert result.status_code == 404
