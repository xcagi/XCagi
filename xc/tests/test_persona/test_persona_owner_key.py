"""拟人 Persy 的持久化键必须是账号级，而不是按对话会话分片。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from app.application.ai_chat.compat.persona import resolve_persona_owner_id


def _request(headers: dict[str, str] | None = None) -> MagicMock:
    request = MagicMock()
    request.headers = headers or {}
    return request


def test_prefers_authenticated_account_over_chat_session():
    with patch(
        "app.infrastructure.auth.dependencies.resolve_session_user",
        return_value=SimpleNamespace(id=2, is_active=True),
    ):
        assert resolve_persona_owner_id(_request()) == "2"


def test_claimed_owner_without_an_active_session_cannot_access_a_profile():
    with patch("app.infrastructure.auth.dependencies.resolve_session_user", return_value=None):
        with pytest.raises(HTTPException) as denied:
            resolve_persona_owner_id(_request({"X-User-ID": "7"}))
    assert denied.value.status_code == 401


def test_history_requires_both_the_authenticated_owner_and_the_requested_conversation():
    from app.application.ai_chat.compat.persona import owned_recent_history
    from app.application.task_conversation_store import task_conversation_store

    body = SimpleNamespace(context={"conversation_id": "foreign"}, user_id="91")
    with patch.object(task_conversation_store, "get_conversation", return_value={"messages": []}) as store:
        assert owned_recent_history("7", body) == []
    store.assert_called_once_with(session_id="foreign", user_id=7, limit=50)
