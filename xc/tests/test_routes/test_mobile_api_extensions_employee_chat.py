"""Administrator chat history, replies and invocation for each employee runtime."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from starlette.requests import Request

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.mobile_routes import (
    admin_actor,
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


def test_extract_employee_reply_text_uses_nested_output_error(mobile_api):
    result = {
        "success": False,
        "result": {
            "outputs": [
                {
                    "handler": "direct_python",
                    "output": {"ok": False, "error": "不支持的 handler：direct_python"},
                }
            ]
        },
    }

    assert "不支持的 handler：direct_python" in mobile_api._extract_employee_reply_text(result)


@pytest.mark.asyncio
async def test_mobile_employee_chat_stream_marks_interactive_payload(mobile_api, monkeypatch, trusted_actor):
    actor = trusted_actor(user_id=9)
    captured: dict[str, object] = {}

    def fake_execute(employee_id, message, payload, **kwargs):
        captured.update(
            {
                "employee_id": employee_id,
                "message": message,
                "payload": payload,
                "kwargs": kwargs,
            }
        )
        return {"success": True, "result": {"outputs": [{"output": "员工已回复"}]}}

    from app.application.employee_runtime import executor

    monkeypatch.setattr(executor, "execute_employee_task_local", fake_execute)

    response = await mobile_api.mobile_employee_chat_stream(
        "emp-1",
        actor.request,
        user=mobile_user(9),
        body={
            "message": "你好",
            "conversation_id": "employee:mod-1:emp-1",
            "mod_id": "mod-1",
        },
    )
    chunks = []
    async for chunk in response.body_iterator:
        chunks.append(chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk))

    payload = captured["payload"]
    assert captured["employee_id"] == "emp-1"
    assert captured["message"] == "你好"
    assert payload["invoke_mode"] == "interactive_chat"
    assert payload["source"] == "mobile_app"
    assert payload["client_surface"] == "mobile_app"
    assert payload["conversation_id"] == "employee:mod-1:emp-1"
    assert payload["mod_id"] == "mod-1"
    assert captured["kwargs"]["user_id"] == 9
    assert any('"type": "done"' in chunk for chunk in chunks)


class TestMobileAdminCursorSuperEmployeeMessages:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_admin_cursor_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        with admin_actor(0):
            result = await mobile_api.mobile_admin_cursor_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_success(self, mobile_api):
        with admin_actor(5), patch.object(mobile_api, "CursorSuperEmployeeService") as svc_cls:
            svc_cls.return_value.list_messages.return_value = [{"id": 1}]
            result = await mobile_api.mobile_admin_cursor_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result is not None

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        err_class = recoverable_error(mobile_api)
        with admin_actor(5), patch.object(mobile_api, "CursorSuperEmployeeService") as svc_cls:
            svc_cls.return_value.list_messages.side_effect = err_class("fail")
            result = await mobile_api.mobile_admin_cursor_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result.status_code == 500


class TestMobileAdminCursorSuperEmployeeInvoke:
    def _body(self):
        b = MagicMock()
        b.message = "hello"
        b.body = ""
        b.context = {}
        return b

    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_admin_cursor_super_employee_invoke(
                request=MagicMock(), body=self._body(), user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        with admin_actor(0):
            result = await mobile_api.mobile_admin_cursor_super_employee_invoke(
                request=Request({"type": "http", "headers": []}), body=self._body(), user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api, mobile_admin):
        with patch.object(mobile_api, "CursorSuperEmployeeService") as svc_cls:
            svc_cls.return_value.invoke.side_effect = ValueError("bad")
            result = await mobile_api.mobile_admin_cursor_super_employee_invoke(
                request=mobile_admin.request,
                body=self._body(),
                user=mobile_user(uid=mobile_admin.user_id),
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api, mobile_admin):
        err_class = recoverable_error(mobile_api)
        with patch.object(mobile_api, "CursorSuperEmployeeService") as svc_cls:
            svc_cls.return_value.invoke.side_effect = err_class("fail")
            result = await mobile_api.mobile_admin_cursor_super_employee_invoke(
                request=mobile_admin.request,
                body=self._body(),
                user=mobile_user(uid=mobile_admin.user_id),
            )
        assert result.status_code == 500

    @pytest.mark.asyncio
    async def test_success(self, mobile_api, mobile_admin):
        with patch.object(mobile_api, "CursorSuperEmployeeService") as svc_cls:
            svc_cls.return_value.invoke.return_value = {"result": "ok"}
            result = await mobile_api.mobile_admin_cursor_super_employee_invoke(
                request=mobile_admin.request,
                body=self._body(),
                user=mobile_user(uid=mobile_admin.user_id),
            )
        assert result is not None


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAdminCodexSuperEmployeeMessages:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1172,1173]: _require_mobile_admin → err."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_admin_codex_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1175,1176]: uid <= 0 → 401."""
        with admin_actor(0):
            result = await mobile_api.mobile_admin_codex_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        """branch [1183,1184]: RECOVERABLE_ERRORS → 500."""
        err_class = list(mobile_api.RECOVERABLE_ERRORS)[0] if mobile_api.RECOVERABLE_ERRORS else Exception
        with admin_actor(5), patch.object(mobile_api, "CodexSuperEmployeeService") as svc_cls:
            svc_cls.return_value.list_messages.side_effect = err_class("fail")
            result = await mobile_api.mobile_admin_codex_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result.status_code == 500


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAdminCodexSuperEmployeeInvoke:
    def _body(self):
        b = MagicMock()
        b.message = "hello"
        b.body = ""
        b.context = {}
        return b

    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1198,1199]: err from _require_mobile_admin."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_admin_codex_super_employee_invoke(
                request=MagicMock(), body=self._body(), user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1202,1203]: uid <= 0 → 401."""
        with admin_actor(0):
            result = await mobile_api.mobile_admin_codex_super_employee_invoke(
                request=Request({"type": "http", "headers": []}), body=self._body(), user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api, mobile_admin):
        """branch [1219,1220]: ValueError from invoke → 400."""
        with patch.object(mobile_api, "CodexSuperEmployeeService") as svc_cls:
            svc_cls.return_value.invoke.side_effect = ValueError("bad input")
            result = await mobile_api.mobile_admin_codex_super_employee_invoke(
                request=mobile_admin.request,
                body=self._body(),
                user=mobile_user(uid=mobile_admin.user_id),
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api, mobile_admin):
        """branch [1224,1225]: RECOVERABLE_ERRORS → 500."""
        err_class = list(mobile_api.RECOVERABLE_ERRORS)[0] if mobile_api.RECOVERABLE_ERRORS else Exception
        with patch.object(mobile_api, "CodexSuperEmployeeService") as svc_cls:
            svc_cls.return_value.invoke.side_effect = err_class("fail")
            result = await mobile_api.mobile_admin_codex_super_employee_invoke(
                request=mobile_admin.request,
                body=self._body(),
                user=mobile_user(uid=mobile_admin.user_id),
            )
        assert result.status_code == 500


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAdminClaudeSuperEmployeeMessages:
    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1240,1241]: err not None."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_admin_claude_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1243,1244]: uid <= 0 → 401."""
        with admin_actor(0):
            result = await mobile_api.mobile_admin_claude_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api):
        """branch [1251,1252]: RECOVERABLE_ERRORS → 500."""
        err_class = list(mobile_api.RECOVERABLE_ERRORS)[0] if mobile_api.RECOVERABLE_ERRORS else Exception
        with admin_actor(5), patch.object(mobile_api, "ClaudeSuperEmployeeService") as svc_cls:
            svc_cls.return_value.list_messages.side_effect = err_class("fail")
            result = await mobile_api.mobile_admin_claude_super_employee_messages(
                request=MagicMock(), limit=80, user=mobile_user()
            )
        assert result.status_code == 500


@pytest.mark.usefixtures("offline_circle_reports")
class TestMobileAdminClaudeSuperEmployeeInvoke:
    def _body(self):
        b = MagicMock()
        b.message = "hello"
        b.body = ""
        b.context = {}
        return b

    @pytest.mark.asyncio
    async def test_require_error(self, mobile_api):
        """branch [1267,1268]: err not None."""
        err_resp = MagicMock()
        err_resp.status_code = 403
        with patch(
            "app.fastapi_routes.mobile_api_extensions._require_mobile_admin",
            return_value=(None, err_resp),
        ):
            result = await mobile_api.mobile_admin_claude_super_employee_invoke(
                request=MagicMock(), body=self._body(), user=mobile_user()
            )
        assert result.status_code == 403

    @pytest.mark.asyncio
    async def test_uid_zero(self, mobile_api):
        """branch [1270,1271]: uid <= 0 → 401."""
        with admin_actor(0):
            result = await mobile_api.mobile_admin_claude_super_employee_invoke(
                request=Request({"type": "http", "headers": []}), body=self._body(), user=mobile_user()
            )
        assert result.status_code == 401

    @pytest.mark.asyncio
    async def test_value_error(self, mobile_api, mobile_admin):
        """branch [1287,1288]: ValueError → 400."""
        with patch.object(mobile_api, "ClaudeSuperEmployeeService") as svc_cls:
            svc_cls.return_value.invoke.side_effect = ValueError("bad")
            result = await mobile_api.mobile_admin_claude_super_employee_invoke(
                request=mobile_admin.request,
                body=self._body(),
                user=mobile_user(uid=mobile_admin.user_id),
            )
        assert result.status_code == 400

    @pytest.mark.asyncio
    async def test_recoverable_error(self, mobile_api, mobile_admin):
        """branch [1292,1293]: RECOVERABLE_ERRORS → 500."""
        err_class = list(mobile_api.RECOVERABLE_ERRORS)[0] if mobile_api.RECOVERABLE_ERRORS else Exception
        with patch.object(mobile_api, "ClaudeSuperEmployeeService") as svc_cls:
            svc_cls.return_value.invoke.side_effect = err_class("fail")
            result = await mobile_api.mobile_admin_claude_super_employee_invoke(
                request=mobile_admin.request,
                body=self._body(),
                user=mobile_user(uid=mobile_admin.user_id),
            )
        assert result.status_code == 500
