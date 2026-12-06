"""Mod 商店对话客户端应用层门面。"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import Any

from app.domain.shared_services.conversation.modstore_adapter import (
    create_modstore_openai_client_from_request,
)

__all__ = ["complete_mod_json", "create_modstore_openai_client_from_request"]


def request_model_scope(request: Any | None):
    if request is None:
        return nullcontext()
    from app.infrastructure.llm.client import llm_client_factory_scope

    return llm_client_factory_scope(lambda: create_modstore_openai_client_from_request(request))


def complete_mod_json(messages: list[dict[str, str]]) -> dict[str, Any] | None:
    """Run optional Mod parsing under its authenticated request or active worker account."""
    from app.domain.model_admission_errors import (
        ModelCircuitOpenError,
        ModelConcurrencyLimitError,
        ModelRateLimitError,
    )
    from app.http.request_context import get_current_http_request
    from app.infrastructure.auth.dependencies import get_logged_in_user
    from app.infrastructure.llm.client import (
        WorkerModelUnavailable,
        has_request_llm_client,
        resolve_mode,
    )
    from app.infrastructure.llm.invoke import chat_completion_openai_format
    from app.infrastructure.llm.model_admission import (
        current_model_owner_id,
        model_rate_limit_scope,
    )
    from app.infrastructure.llm.providers.modstore_provider import ModstoreProvider
    from app.utils.async_runtime import run_coroutine_sync
    from app.utils.resilience.rate_limiter import RateLimitBackendError

    if resolve_mode() == "offline":
        return None
    request = get_current_http_request()
    provider = None
    limits: AbstractContextManager[None] = nullcontext()
    if request is not None:
        user = get_logged_in_user(request)
        bound_owner = current_model_owner_id()
        if bound_owner and bound_owner != str(user.id):
            return None
        if not (bound_owner and has_request_llm_client()):
            client = create_modstore_openai_client_from_request(request)
            if not client.adapter.auth_token:
                return None
            provider = ModstoreProvider(client.adapter)
        limits = model_rate_limit_scope({"local_user_id": user.id, "tenant_id": user.tenant_id})
    elif not (has_request_llm_client() and current_model_owner_id()):
        return None
    try:
        with limits:
            return run_coroutine_sync(
                chat_completion_openai_format(
                    messages,
                    profile="mod_json",
                    provider=provider,
                    temperature=0,
                    response_format={"type": "json_object"},
                )
            )
    except (
        WorkerModelUnavailable,
        ModelRateLimitError,
        ModelConcurrencyLimitError,
        ModelCircuitOpenError,
        RateLimitBackendError,
    ):
        return None
