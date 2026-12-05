"""Tenant and life binding shared by the stdlib audit gate and host verification."""

from __future__ import annotations

from typing import Any
from uuid import UUID


def validate_scope(value: Any) -> dict[str, Any]:
    """Use the exact host tenant and canonical persistent UUID4, not session hints."""
    if not isinstance(value, dict):
        raise ValueError("missing independent certificate scope")
    tenant, life = value.get("tenant_id"), value.get("life_id")
    if type(tenant) is not int or tenant <= 0 or not isinstance(life, str):
        raise ValueError("invalid independent certificate scope")
    identifier = UUID(life)
    if identifier.version != 4 or str(identifier) != life:
        raise ValueError("invalid independent certificate life_id")
    return {"tenant_id": tenant, "life_id": life}
