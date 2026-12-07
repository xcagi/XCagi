"""HTTP dependencies shared by the ELT routers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

from fastapi import HTTPException

from app.application.elt.availability import elt_unavailability
from app.application.elt.errors import EltError


def _http_error(exc: EltError) -> HTTPException:
    return HTTPException(
        status_code=exc.status_code, detail={"code": exc.code, "message": exc.message}
    )


def require_elt_center(resolve_sku: Callable[[], str | None]) -> None:
    error = elt_unavailability(resolve_sku)
    if error is not None:
        raise _http_error(error)


def elt_error_boundary() -> Iterator[None]:
    try:
        yield
    except EltError as exc:
        raise _http_error(exc) from exc


def elt_user_id(user: Any) -> int:
    value = getattr(user, "id", None)
    if value is None:
        value = getattr(user, "user_id", None)
    if value is None:
        raise HTTPException(
            status_code=401,
            detail={"code": "ELT_USER_REQUIRED", "message": "请先登录"},
        )
    return int(value)
