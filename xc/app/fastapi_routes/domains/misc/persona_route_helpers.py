"""Request identity helpers for persona-backed Butler routes."""

from __future__ import annotations

from fastapi import Request


def resolve_persona_user_id(
    request: Request,
    body: dict | None = None,
    *,
    query_user_id: str | None = None,
) -> str:
    """Return the profile owner bound to the current authenticated account."""
    from app.application.ai_chat.compat.persona import resolve_persona_owner_id

    return resolve_persona_owner_id(request)
