"""Fixed loopback transport shared by the product UI and approved Agent tools."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any

_BASE = "http://127.0.0.1:8793/api/kellai/integrations/xcmax/"


class KellaiRequestError(RuntimeError):
    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise KellaiRequestError("客来来连接不允许重定向", 502)


_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
_PATH = re.compile(
    r"(?:channels|data-status|customers(?:\?limit=[0-9]+)?|"
    r"customers/[0-9]+/conversations(?:\?(?:limit=[0-9]+|"
    r"message_id=(?:[A-Za-z0-9_.~-]|%[0-9A-Fa-f]{2})+&limit=1))?|"
    r"messages/send|messages/requests/[A-Za-z0-9_-]{12,128}(?:/provider-message|"
    r"/provider-reply\?message_id=[1-9][0-9]{0,18}|/provider-replies\?after_id=(?:0|[1-9][0-9]{0,18}))?)"
)


_RECEPTION_READ = re.compile(
    r"reception/(?:sources(?:/[A-Za-z0-9_-]{1,80}/(?:official|grant))?"
    r"|(?:connections|bindings)/[a-f0-9]{64})"
)
_RECEPTION_WRITE = {"reception/connections", "reception/bindings", "reception/authorization-requests"}


def request_kellai(
    path: str, connection: dict[str, Any], body: dict[str, Any] | None = None, *, opener=None
) -> dict[str, Any]:
    """Never retry a write: lost responses must be reconciled by its request ID."""
    reception = bool(_RECEPTION_READ.fullmatch(path)) if body is None else path in _RECEPTION_WRITE
    if not reception and (not _PATH.fullmatch(path) or body is not None and path != "messages/send"):
        raise KellaiRequestError("客来来请求路径无效", 422)
    from app.application.kellai_binding_app_service import (
        KellaiAuthorizationError,
        ScopedConnection,
        scoped_connection,
    )
    from app.domain.shared_services.kellai_binding_store import outbound_grant
    from app.domain.shared_services.kellai_credentials import KellaiCredentialError
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError

    if reception:
        scope = "channels.reception"
    elif path.endswith("/provider-message") or any(
        suffix in path for suffix in ("/provider-reply?", "/provider-replies?")
    ):
        scope = "customer_conversations.read"
    elif path.startswith("messages/"):
        scope = "messages.send"
    elif path == "channels":
        scope = "channels.read"
    elif "/conversations" in path:
        scope = "customer_conversations.read"
    else:
        scope = "customer_profiles.read"
    try:
        if (
            not isinstance(connection, ScopedConnection)
            or connection.get("authorized_scope") != scope
        ):
            raise KellaiRequestError("客来来操作需要有效的账号和逐项授权", 403)
        live = scoped_connection(context=connection.context, scope=scope)
        if live["connection_id"] != connection["connection_id"]:
            raise KellaiRequestError("原客来来授权已失效", 403)
        if body is not None and "expected_owner_binding_id" in connection:
            live["expected_owner_binding_id"] = connection["expected_owner_binding_id"]
        with outbound_grant(live, scope) as token:
            if not reception:
                return _dispatch(path, token, body, opener)
            # The wallet owns the provider secret. No peer exceptions, tokens, arbitrary
            # provider payloads or redirect URLs may escape the reception boundary.
            try:
                result = _dispatch(path, token, body, opener)
                if token not in json.dumps(result, ensure_ascii=False):
                    return result
            except (KellaiRequestError, ValueError, TypeError, AttributeError, OSError):
                pass
            raise KellaiRequestError("客来来接待回读不可用，请核对原授权和回执") from None
    except (KellaiAuthorizationError, AgentModAuthorizationError):
        raise KellaiRequestError("客来来授权已失效", 403) from None
    except KellaiCredentialError as exc:
        raise KellaiRequestError(str(exc)) from None


def _dispatch(path, token, body, opener):
    receipt_id = (
        str((body or {}).get("client_request_id") or "")
        if path == "messages/send"
        else path.removeprefix("messages/requests/")
        if path.startswith("messages/requests/") and path.count("/") == 2
        else ""
    )
    request = urllib.request.Request(
        f"{_BASE}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None,
        method="POST" if body is not None else "GET",
    )
    payload: object
    try:
        with (opener or _OPENER.open)(request, timeout=30 if body is not None else 5) as response:
            raw = response.read(262145) if path.startswith("reception/") else response.read()
            if path.startswith("reception/") and len(raw) > 262144:
                raise KellaiRequestError("客来来接待响应过大", 502)
            payload = json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if path.startswith("reception/"):
            raise KellaiRequestError("客来来接待请求未确认") from None
        try:
            error = json.loads(exc.read().decode("utf-8"))
            detail = error.get("detail") or error.get("error")
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("error")
        except (ValueError, OSError):
            detail = None
        if (
            path == "messages/send"
            and receipt_id
            and exc.code == 409
            and detail == "requires_desktop_execution"
        ):
            # A configuration change must not hide an earlier dispatch with
            # this ID. Read the ledger before declaring this request unsent.
            try:
                _dispatch(f"messages/requests/{receipt_id}", token, None, opener)
            except KellaiRequestError as lookup_error:
                if lookup_error.status_code != 404:
                    raise
            else:
                # This read does not prove the new POST has the original body.
                # Keep it a conflict and let the caller explicitly query the ID.
                raise KellaiRequestError(
                    "原请求已有发送账本，请查询原回执，不要变更内容复用请求号", 409
                ) from exc
            return {
                "success": False,
                "data": {
                    "request_id": receipt_id,
                    "status": "requires_desktop_execution",
                    "success": False,
                    "persisted": False,
                    "error": "此渠道需要在客来来桌面端执行，当前请求未外发",
                },
            }
        if isinstance(detail, str) and (token in detail or "bearer " in detail.lower()):
            detail = None
        raise KellaiRequestError(
            detail if isinstance(detail, str) else "客来来拒绝了请求，请检查授权和连接状态",
            exc.code if 400 <= exc.code < 600 else 502,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        raise KellaiRequestError(
            "客来来暂不可达；发送结果可能未知，请查询原请求回执后再操作"
        ) from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    if receipt_id:
        # A valid failed/unknown receipt has success=false. Preserve its
        # outcome instead of converting a known rejection into a transport error.
        if (
            isinstance(payload, dict)
            and isinstance(data, dict)
            and data.get("request_id") == receipt_id
            and isinstance(data.get("status"), str)
            and data["status"]
            in {
                "sending",
                "unknown",
                "accepted",
                "delivered",
                "failed",
                "cancelled",
                "requires_desktop_execution",
                "rejected",
            }
        ):
            return payload
        raise KellaiRequestError("客来来回执与原请求不符，请查询原请求回执", 502)
    if not isinstance(payload, dict) or not payload.get("success") or "data" not in payload:
        raise KellaiRequestError("客来来响应无效，请查询原请求回执", 502)
    return payload
