"""Trusted identity helpers for durable task runtime context."""

from __future__ import annotations

from contextvars import ContextVar
from typing import Any

from app.infrastructure.tenant_scope import current_tenant_id

# Context is copied into asyncio tasks and to_thread; the receipt is shared.
observed_chat_run: ContextVar[dict[str, str] | None] = ContextVar("observed_chat_run", default=None)


def publish_admitted_chat_run(run_id: str, turn_id: str) -> None:
    receipt = observed_chat_run.get()
    if receipt is not None and receipt.get("turn_id") == turn_id:
        receipt.setdefault("run_id", run_id)


def attach_scoped_tenant(runtime_context: dict[str, Any]) -> None:
    """Copy only the already-authenticated request tenant into task context."""
    tenant_id = current_tenant_id()
    if tenant_id is not None:
        runtime_context["tenant_id"] = str(tenant_id)


def authenticated_task_owner(user_id: str, runtime_context: dict[str, Any]) -> str:
    """Prefer the authenticated local actor for durable task ownership."""
    return str(
        runtime_context.get("local_user_id") or runtime_context.get("actor_id") or user_id
    ).strip()


def scoped_conversation_user_id(user_id: str, context: dict[str, Any] | None) -> str:
    """Bind transient history and pending actions to the authenticated owner."""
    ctx = context or {}
    owner = ctx.get("local_user_id") or ctx.get("actor_id")
    if not owner:
        return user_id
    import hashlib
    import json

    scope = [
        str(ctx.get("tenant_id") or ""),
        str(owner),
        str(ctx.get("mod_id") or ctx.get("active_mod_id") or ""),
        str(ctx.get("session_id") or ctx.get("conversation_id") or user_id),
    ]
    return "chat:" + hashlib.sha256(json.dumps(scope, default=str).encode()).hexdigest()


def scoped_personal_memory_id(context: dict[str, Any] | None) -> str:
    """Return an authenticated owner's cross-session memory namespace.

    Conversation history and pending workflows stay session-scoped. Recallable
    personal memory survives a new conversation, while tenant and Mod boundaries
    keep one user's memory isolated across product scopes.
    """
    import hashlib
    import json

    from app.application.task_conversation_store import durable_user_id

    ctx = context or {}
    owner = durable_user_id(ctx.get("local_user_id") or ctx.get("actor_id"))
    if owner is None:
        return ""
    scope = [
        str(ctx.get("tenant_id") or ""),
        str(owner),
        str(ctx.get("mod_id") or ctx.get("active_mod_id") or ""),
    ]
    return (
        "personal-memory:v1:"
        + hashlib.sha256(json.dumps(scope, ensure_ascii=False).encode()).hexdigest()
    )


def authorized_personal_memory_id(context: dict[str, Any]) -> str:
    """Resolve a namespace only after validating the server-bound live actor."""
    from app.infrastructure.auth.agent_mod_scope import validate_actor_context

    if validate_actor_context(context) is not None:
        return ""
    # The live session validator binds user_id and actor_id, not the legacy
    # local_user_id alias. Never let that alias choose another memory owner.
    authenticated_owner = str(context.get("user_id") or "")
    selected_owner = str(context.get("local_user_id") or context.get("actor_id") or "")
    if not authenticated_owner or selected_owner != authenticated_owner:
        return ""
    return scoped_personal_memory_id(context)
