"""Compatibility adapter to the single client-shell session cookie policy."""

from collections.abc import Mapping
from dataclasses import dataclass

from fastapi import Request, Response

from app.infrastructure.auth.client_shell_session import (
    attach_session_cookie,
    clear_session_cookie,
)


@dataclass(frozen=True)
class SessionCookies:
    environ: Mapping[str, str]

    def attach(
        self, response: Response, session_id: str | None, request: Request | None = None
    ) -> Response:
        return attach_session_cookie(response, session_id, request, environ=self.environ)

    def remove(self, response: Response, request: Request | None = None) -> Response:
        clear_session_cookie(response, request, environ=self.environ)
        response.delete_cookie("xcagi_elt_notice", path="/")
        return response
