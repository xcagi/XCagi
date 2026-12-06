"""Compatibility views over the host's conversation and transcript services."""

import logging

from app.application.task_conversation_store import durable_user_id, task_conversation_store
from app.domain.shared_services.conversation_service import get_conversation_service
from app.http.request_context import get_current_http_request
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _owner(user_id: str | None = None) -> int | None:
    """Bind HTTP callers to the authenticated account; never derive an actor from a session."""
    request = get_current_http_request()
    explicit = user_id not in (None, "default")
    supplied = durable_user_id(user_id)
    if request is None:
        return supplied
    from app.infrastructure.auth.conversation_scope import verified_conversation_identity
    from app.infrastructure.auth.dependencies import get_logged_in_user

    actor, _scope = verified_conversation_identity(request, get_logged_in_user(request))
    if explicit and supplied != int(actor):
        raise PermissionError("Conversation owner differs from the authenticated account")
    return int(actor)


def _write_owner(user_id: str) -> str:
    owner = _owner(user_id)
    if owner is None:
        raise PermissionError("A durable conversation owner is required")
    return str(owner)


class ConversationApplicationService:
    def save_message(
        self,
        session_id: str,
        user_id: str,
        role: str,
        content: str,
        intent: str = "",
        metadata: str = "",
    ) -> int:
        owner = _write_owner(user_id)
        message_id = get_conversation_service().save_message(
            session_id, owner, role, content, intent, metadata
        )
        try:
            from app.neuro_bus.application_neuro_bridge import (
                neuro_notify_conversation_message_saved,
            )

            neuro_notify_conversation_message_saved(
                session_id, owner, role, intent, message_id=message_id
            )
        except RECOVERABLE_ERRORS:
            logger.debug("neuro_notify_conversation_message_saved skipped", exc_info=True)
        return message_id

    def get_session_messages(self, session_id: str, limit: int = 50) -> list[tuple]:
        owner = _owner()
        if owner is None:
            return []
        rows = get_conversation_service().get_session_messages(
            session_id, limit, user_id=str(owner)
        )
        return [
            (row_id, role, content, intent, metadata, created.isoformat() if created else None)
            for row_id, _, _, role, content, intent, metadata, created in rows
        ]

    def create_session(self, user_id: str = "default") -> str:
        return get_conversation_service().create_session(_write_owner(user_id))

    def get_or_create_session(self, user_id: str = "default") -> str:
        return get_conversation_service().create_session(_write_owner(user_id), reuse_latest=True)

    def get_sessions(self, user_id: str = "default", limit: int = 10) -> list[dict]:
        owner = _owner(user_id)
        if owner is None:
            return []
        sessions = task_conversation_store.list_sessions(
            user_id=owner, limit=limit, newest_created=True
        )
        return [
            {
                "session_id": row["session_id"],
                "user_id": owner,
                "created_at": row["created_at"],
                "updated_at": row["last_message_at"],
            }
            for row in sessions
        ]

    def delete_session(self, session_id: str) -> bool:
        owner = _owner()
        if owner is None:
            return False
        return get_conversation_service().delete_session(session_id, user_id=str(owner))


_conversation_app_service: ConversationApplicationService | None = None


def get_conversation_app_service() -> ConversationApplicationService:
    global _conversation_app_service
    if _conversation_app_service is None:
        _conversation_app_service = ConversationApplicationService()
    return _conversation_app_service
