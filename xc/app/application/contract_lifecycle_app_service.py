"""Application facade for contract lifecycle operations."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


def handle_esign_webhook(
    payload: dict[str, Any], *, provider: str, complete_local_task: Callable[[], None] | None = None
) -> dict[str, Any]:
    from app.domain.shared_services.contract_lifecycle import handle_esign_webhook as impl

    return impl(payload, provider=provider, complete_local_task=complete_local_task)
