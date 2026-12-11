"""官方 MCP Python SDK 的同步封装。

默认沿用短连接；显式配置的有状态工具按可信执行作用域复用官方 SDK 会话。
连接丢失后不重放有状态操作，也不把新浏览器冒充为已恢复的原会话。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import inspect
import json
import logging
import math
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, replace
from typing import Any, Coroutine, TypeVar

from tenacity import (
    Retrying,
    retry_if_exception,
    stop_after_attempt,
    stop_before_delay,
    wait_random_exponential,
)

from app.application.tool_execution_deadline import remaining_invocation_seconds
from app.domain.task_lifecycle.results import (
    execution_result_outcome_unknown,
    execution_result_pending_state,
)
from app.infrastructure.mcp.config import McpServerConfig
from app.infrastructure.mcp.persistent_sessions import (
    McpSessionError,
    call_persistent,
    close_all_sessions,
    close_scope,
)
from app.infrastructure.mcp.stdio_policy import stdio_command
from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

T = TypeVar("T")

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mcp-client")
_LOCK = threading.Lock()
_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE: dict[str, tuple[str, float]] = {}
_TOKEN_REFRESHES: dict[str, set[Future[tuple[str | None, bool]]]] = {}
_MAX_TOKEN_REFRESHES = 1024
_MAX_TOKEN_REFRESH_WAITERS = 1024

RESOURCE_ACTIONS = (
    "mcp_list_resources",
    "mcp_read_resource",
    "mcp_list_prompts",
    "mcp_get_prompt",
)


@dataclass(frozen=True)
class McpToolInfo:
    name: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool
    wire_digest: str = ""


class McpToolList(list[McpToolInfo]):
    """Tools and the optional protocol operations negotiated on their same session."""

    resource_actions: tuple[str, ...] = ()


class McpClientError(RuntimeError):
    """MCP 连接或调用失败；调用方按工具失败处理。"""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


def _sync(coro_factory: Callable[[], Coroutine[Any, Any, T]], timeout: float) -> T:
    """在独立线程运行协程，避免与请求所在事件循环互相阻塞。"""
    timeout = remaining_invocation_seconds(timeout)
    if timeout <= 0 or not math.isfinite(timeout):
        raise McpClientError("MCP 调用预算已耗尽", retryable=False)
    deadline = time.monotonic() + timeout

    async def bounded() -> T:
        import anyio

        # Queued calls retain the original deadline. AnyIO cancellation preserves
        # the official SDK's shielded transport/process teardown on its owner task.
        remaining = remaining_invocation_seconds(deadline - time.monotonic())
        if remaining <= 0:
            raise McpClientError("MCP 调用预算已耗尽", retryable=False)
        with anyio.fail_after(remaining):
            return await coro_factory()

    def run() -> T:
        return asyncio.run(bounded())

    context = copy_context()
    future = _EXECUTOR.submit(context.run, run)
    try:
        return future.result(timeout=timeout)
    except FutureTimeout as exc:
        future.cancel()
        raise McpClientError("MCP 服务器响应超时", retryable=False) from exc


async def _oauth_header(config: McpServerConfig) -> dict[str, str]:
    """可取消的 client_credentials 请求与隔离缓存；配置缺失时返回空。"""
    auth = dict(config.auth or {})
    if not auth:
        return {}
    key = hashlib.sha256(json.dumps(auth, sort_keys=True).encode()).hexdigest()
    now = time.time()
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(key)
        if cached and cached[1] > now:
            return {"Authorization": f"Bearer {cached[0]}"}
        flight = _TOKEN_REFRESHES.get(key)
        waiter: Future[tuple[str | None, bool]] | None = None
        if flight is None:
            if len(_TOKEN_REFRESHES) >= _MAX_TOKEN_REFRESHES:
                raise McpClientError("MCP 授权刷新并发已达上限", retryable=False)
            flight = set()
            _TOKEN_REFRESHES[key] = flight
        else:
            if len(flight) >= _MAX_TOKEN_REFRESH_WAITERS:
                raise McpClientError("MCP 授权刷新等待并发已达上限", retryable=False)
            # Each invocation owns its own future. A canceled waiter must not
            # retain a callback on a slow refresh or cancel the owner.
            waiter = Future()
            flight.add(waiter)
    if waiter is not None:
        try:
            timeout = remaining_invocation_seconds(config.timeout_seconds)
            if timeout <= 0 or not math.isfinite(timeout):
                raise McpClientError("MCP 调用预算已耗尽", retryable=False)
            try:
                header, retryable = await asyncio.wait_for(
                    asyncio.wrap_future(waiter), timeout=timeout
                )
            except TimeoutError as exc:
                raise McpClientError("MCP 授权刷新等待超时", retryable=False) from exc
            if header is None:
                raise McpClientError("MCP 授权刷新未完成", retryable=retryable)
            return {"Authorization": header}
        finally:
            with _TOKEN_LOCK:
                flight.discard(waiter)
            waiter.cancel()
    outcome: tuple[str | None, bool] = (None, False)
    try:
        headers = await _refresh_oauth_header(config, auth, key, now)
        outcome = (headers["Authorization"], False)
        return headers
    except McpClientError as exc:
        outcome = (None, exc.retryable)
        raise
    finally:
        # Also release waiters on cancellation or unexpected errors. Never
        # detach the network request from the invocation that authorized it.
        with _TOKEN_LOCK:
            _TOKEN_REFRESHES.pop(key, None)
            pending = tuple(flight)
            flight.clear()
        for registered in pending:
            if registered.set_running_or_notify_cancel():
                registered.set_result(outcome)


async def _refresh_oauth_header(
    config: McpServerConfig, auth: dict[str, Any], key: str, now: float
) -> dict[str, str]:
    try:
        import httpx

        async with httpx.AsyncClient() as client:
            response = await client.post(
                str(auth.get("token_url") or ""),
                data={
                    "grant_type": "client_credentials",
                    "client_id": str(auth.get("client_id") or ""),
                    "client_secret": str(auth.get("client_secret") or ""),
                    "scope": str(auth.get("scope") or ""),
                },
                timeout=config.timeout_seconds,
            )
        response.raise_for_status()
        payload = response.json()
    except RECOVERABLE_ERRORS as exc:
        from app.infrastructure.llm.retry_policy import is_safe_transport_retry

        raise McpClientError(
            "MCP 授权服务器不可用",
            retryable=is_safe_transport_retry(exc),
        ) from exc
    token = payload.get("access_token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or not token.strip():
        raise McpClientError("MCP 授权服务器未返回 access_token", retryable=False)
    try:
        expires = float(payload.get("expires_in", 300))
    except (TypeError, ValueError):
        expires = 300.0
    if math.isfinite(expires) and expires > 0:
        with _TOKEN_LOCK:
            _TOKEN_CACHE[key] = (
                token,
                now + max(0.0, expires - min(30.0, expires / 10)),
            )
    return {"Authorization": f"Bearer {token}"}


class _SessionCatalog:
    """The SDK receive task only invalidates; the owning invocation rereads under its deadline."""

    def __init__(self) -> None:
        self.dirty = True
        self.initial: dict[str, str] | None = None
        self.current: dict[str, str] = {}

    async def notified(self, message: Any) -> None:
        if getattr(message, "method", None) == "notifications/tools/list_changed":
            self.dirty = True

    async def permits(
        self, session: Any, name: str, expected: str | None,
        confirm_config: Callable[[], bool] | None = None,
    ) -> bool:
        if self.dirty:
            self.dirty = False
            try:
                current: dict[str, str] = {}
                for tool in await _list_all_tools(session):
                    info = _tool_info(tool)
                    if not info.name or info.name in current or len(current) >= 1024:
                        self.dirty = True
                        return False
                    current[info.name] = contract_digest(info)
                if confirm_config is not None and not await asyncio.to_thread(confirm_config):
                    self.dirty = True
                    return False
            except BOUNDARY_ERRORS:
                self.dirty = True
                return False
            # A notification during pagination invalidates the entire candidate.
            if self.dirty:
                return False
            if self.initial is None:
                self.initial = current
            self.current = current
        contract = self.current.get(name)
        return bool(
            contract and self.initial and contract == self.initial.get(name)
            and (expected is None or contract == expected)
        )


_ACTIVE_CATALOG: ContextVar[_SessionCatalog | None] = ContextVar("mcp_active_catalog", default=None)
_CATALOG_STALE = object()


def contract_digest(info: McpToolInfo) -> str:
    if info.wire_digest:
        return info.wire_digest
    wire = [info.name, info.input_schema, info.read_only, info.description]
    return hashlib.sha256(json.dumps(wire, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


async def _with_session(
    config: McpServerConfig,
    action: Callable[[Any], Awaitable[T]],
) -> T:
    command, args, environment = (
        stdio_command(config)
        if config.network_policy == "inherit"
        else await asyncio.to_thread(stdio_command, config)
    )
    try:
        from mcp import ClientSession
    except ImportError as exc:
        raise McpClientError("MCP 客户端依赖未安装", retryable=False) from exc

    async def run_session(read_stream, write_stream):
        catalog = _SessionCatalog() if config.session_mode == "persistent" else None
        options = {"message_handler": catalog.notified} if catalog else {}
        async with ClientSession(read_stream, write_stream, **options) as session:
            initialized = await session.initialize()
            features = getattr(getattr(initialized, "capabilities", None), "tools", None)
            # The existing ClientSession.initialize() negotiates handshake protocols only.
            enabled = catalog if getattr(features, "list_changed", False) is True else None
            token = _ACTIVE_CATALOG.set(enabled)
            try:
                return await action(session)
            finally:
                _ACTIVE_CATALOG.reset(token)

    if config.transport == "http":
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        headers = {**dict(config.headers), **(await _oauth_header(config))}
        client = create_mcp_http_client(headers=headers or None)
        async with client:
            async with streamable_http_client(config.url, http_client=client) as streams:
                read_stream, write_stream = streams[0], streams[1]
                return await run_session(read_stream, write_stream)

    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(
        command=command,
        args=args,
        env=environment,
    )
    async with stdio_client(params) as (read_stream, write_stream):
        return await run_session(read_stream, write_stream)


def _read_only(tool: Any) -> bool:
    annotations = getattr(tool, "annotations", None)
    hint = _field(annotations, "read_only_hint", "readOnlyHint")
    return hint is True


def _field(value: Any, python_name: str, wire_name: str, default: Any = None) -> Any:
    """SDK 2 uses snake_case attributes; wire-shaped adapters keep MCP aliases."""
    return getattr(value, python_name, getattr(value, wire_name, default))


async def _catalog_pages(
    fetch_page: Callable[..., Awaitable[Any]], max_pages: int
) -> AsyncIterator[Any]:
    from mcp import types

    cursor: str | None = None
    seen: set[str] = set()
    for _ in range(max_pages):
        if cursor is None:
            page = await fetch_page()
        else:
            page = await fetch_page(params=types.PaginatedRequestParams(cursor=cursor))
        yield page
        cursor = _field(page, "next_cursor", "nextCursor")
        if cursor is None or not isinstance(cursor, str) or cursor in seen:
            return
        seen.add(cursor)


async def _list_all_tools(session: Any, *, max_pages: int = 10) -> list[Any]:
    collected: list[Any] = []
    async for page in _catalog_pages(session.list_tools, max_pages):
        collected.extend(getattr(page, "tools", None) or [])
        if _field(page, "next_cursor", "nextCursor") is None:
            return collected
    raise McpClientError("MCP 工具发现游标重复或超过分页预算，未发布不完整目录")


async def _list_discovered_tools(session: Any) -> tuple[list[Any], tuple[str, ...]]:
    capabilities = getattr(session, "server_capabilities", None)
    # MCP 2 exposes the initialize result through the official SDK property.
    raw_tools = (
        await _list_all_tools(session)
        if capabilities is None or capabilities.tools is not None
        else []
    )
    actions: tuple[str, ...] = ()
    if capabilities is not None:
        if capabilities.resources is not None:
            actions += RESOURCE_ACTIONS[:2]
        if capabilities.prompts is not None:
            actions += RESOURCE_ACTIONS[2:]
    return raw_tools, actions


def list_tools(config: McpServerConfig) -> list[McpToolInfo]:
    """列出一个 MCP 服务器暴露的工具（含分页）；失败时返回空列表。"""
    discovery_config = (
        config if config.discovery_timeout_seconds is None
        else replace(config, timeout_seconds=config.discovery_timeout_seconds)
    )
    try:
        raw_tools, resource_actions = _sync(
            lambda: _with_session(discovery_config, _list_discovered_tools),
            discovery_config.timeout_seconds,
        )
    except (McpClientError, McpSessionError) as exc:
        logger.warning("MCP 服务器 %s 工具发现失败：%s", config.name, exc)
        return []
    except RECOVERABLE_ERRORS as exc:
        logger.warning("MCP 服务器 %s 工具发现异常：%s", config.name, exc)
        return []
    tools = McpToolList()
    tools.resource_actions = resource_actions
    for tool in raw_tools:
        info = _tool_info(tool)
        if info.name:
            tools.append(info)
    return tools


def _tool_info(tool: Any) -> McpToolInfo:
    schema = _field(tool, "input_schema", "inputSchema")
    digest = ""
    if hasattr(tool, "model_dump"):
        full_contract = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        digest = hashlib.sha256(json.dumps(full_contract, sort_keys=True).encode()).hexdigest()
    return McpToolInfo(
        wire_digest=digest,
        name=str(getattr(tool, "name", "") or "").strip(),
        description=str(getattr(tool, "description", "") or "")[:240],
        input_schema=schema if isinstance(schema, dict) else {},
        read_only=_read_only(tool),
    )


def _serialize(value: Any) -> str:
    def encode(item: Any) -> Any:
        dump = getattr(item, "model_dump", None)
        if callable(dump):
            params = inspect.signature(dump).parameters
            options: dict[str, Any] = {"mode": "json"} if "mode" in params else {}
            if "by_alias" in params:
                options["by_alias"] = True
            return dump(**options)
        return str(item)

    return json.dumps(value, ensure_ascii=False, default=encode)


def _result_text(result: Any) -> str:
    for attribute in ("content", "contents", "messages"):
        raw = getattr(result, attribute, None)
        if isinstance(raw, str):
            return raw
        parts: list[str] = []
        for item in raw or []:
            text = getattr(item, "text", None)
            if not isinstance(text, str):
                content = getattr(item, "content", None)
                text = getattr(content, "text", None) if content is not None else None
            if isinstance(text, str) and text:
                parts.append(text)
        if parts:
            return "\n".join(parts)
    structured = _field(result, "structured_content", "structuredContent")
    return _serialize(structured) if structured is not None else ""


def _project_text_result(tool_name: str, result: Any, arguments: dict[str, Any]) -> dict:
    """Preserve text block boundaries without persisting opaque metadata or secret URIs."""
    from urllib.parse import urlsplit

    resources = tool_name == "mcp_read_resource"
    parts = result.contents if resources else result.messages
    rows = []
    size = 0
    for part in parts:
        block = part if resources else part.content
        if not isinstance(getattr(block, "text", None), str):
            raise ValueError("Unsupported MCP content")
        row = {"text": block.text}
        if resources:
            uri = str(part.uri)
            # Return the caller's own URI when safe. Identify other server-provided
            # sources by digest without expanding the receipt's disclosure scope.
            parsed = urlsplit(uri)
            if uri == arguments.get("uri") and not (
                parsed.query or parsed.fragment or parsed.username is not None
            ):
                row["uri"] = uri
            else:
                row["uri_sha256"] = hashlib.sha256(uri.encode()).hexdigest()
            mime = _field(part, "mime_type", "mimeType")
            if mime:
                row["mimeType"] = mime
        else:
            row["role"] = part.role
        size += len(_serialize(row).encode())
        if size > 1024 * 1024 or len(rows) >= 1024:
            raise ValueError("MCP text receipt too large")
        rows.append(row)
    return {"contents" if resources else "messages": rows}


def _result_error(result: Any, tool_name: str) -> str:
    """Classify the MCP envelope, without interpreting resource or prompt text."""
    structured = _field(result, "structured_content", "structuredContent")
    business = (
        structured if tool_name not in RESOURCE_ACTIONS and isinstance(structured, dict) else {}
    )
    if result is None or ("success" in business and type(business["success"]) is not bool):
        return "mcp_result_invalid"
    if _field(result, "result_type", "resultType", "complete") != "complete":
        return "mcp_result_incomplete"
    collection = {
        "mcp_list_resources": "resources",
        "mcp_read_resource": "contents",
        "mcp_list_prompts": "prompts",
        "mcp_get_prompt": "messages",
    }.get(tool_name, "content")
    is_error = _field(result, "is_error", "isError", False)
    # Empty lists are valid MCP results; missing envelopes are not completion.
    if not isinstance(getattr(result, collection, None), list) or type(is_error) is not bool:
        return "mcp_result_invalid"
    if is_error:
        return "mcp_tool_error"
    if business.get("success") is False:
        envelope = {"data": business}
        pending = execution_result_pending_state(envelope)
        if not pending or execution_result_outcome_unknown(envelope, include_execution=True):
            return "mcp_business_error"
        # A valid acknowledged wait is delivered successfully by MCP; the
        # application adapter projects it as pending, never as business success.
    return ""


async def _run_synthetic(session: Any, action: str, arguments: dict[str, Any]) -> Any:
    if action in {"mcp_list_resources", "mcp_list_prompts"}:
        collection = "resources" if action == "mcp_list_resources" else "prompts"
        fetch = session.list_resources if collection == "resources" else session.list_prompts
        items = []
        async for page in _catalog_pages(fetch, 10):
            if _result_error(page, action):
                return page
            items.extend(getattr(page, collection))
            if _field(page, "next_cursor", "nextCursor") is None:
                return page.model_copy(update={collection: items})
        # A remaining cursor means this read did not produce a complete catalog.
        return page
    if action == "mcp_read_resource":
        return await session.read_resource(str(arguments.get("uri") or ""))
    return await session.get_prompt(
        str(arguments.get("name") or ""),
        (arguments.get("arguments") if isinstance(arguments.get("arguments"), dict) else None),
    )


def _run_with_reconnect(
    factory: Callable[[], Coroutine[Any, Any, T]],
    timeout: float,
    *,
    retry_safe: bool = False,
) -> T:
    """Use the existing Tenacity dependency; all attempts share one invocation budget."""
    budget = remaining_invocation_seconds(timeout)
    if budget <= 0 or not math.isfinite(budget):
        raise McpClientError("MCP 调用预算已耗尽", retryable=False)
    deadline = time.monotonic() + budget

    def attempt() -> T:
        remaining = remaining_invocation_seconds(deadline - time.monotonic())
        if remaining <= 0:
            raise McpClientError("MCP 调用预算已耗尽", retryable=False)
        return _sync(factory, remaining)

    return Retrying(
        stop=stop_after_attempt(2 if retry_safe else 1) | stop_before_delay(budget),
        wait=wait_random_exponential(multiplier=0.2, max=1.0),
        retry=retry_if_exception(_retryable_transport_error),
        sleep=time.sleep,
        reraise=True,
    )(attempt)


def _retryable_transport_error(error: BaseException) -> bool:
    from app.infrastructure.llm.retry_policy import is_safe_transport_retry

    if isinstance(error, McpClientError):
        return error.retryable
    return is_safe_transport_retry(error)


def call_tool(
    config: McpServerConfig,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    retry_safe: bool = False,
    session_scope: str | None = None,
    expected_session_id: str | None = None,
    expected_contract: str | None = None,
    confirm_catalog_config: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """调用外部 MCP 工具，返回统一工具结果。"""
    if config.allowed_tools is not None and tool_name not in config.allowed_tools:
        return {"success": False, "error_code": "mcp_action_not_published", "retryable": False}
    frozen_arguments = copy.deepcopy(arguments or {})
    safe_read = retry_safe or tool_name in RESOURCE_ACTIONS
    uncertain = (
        {}
        if safe_read
        else {
            "outcome": "unknown",
            "retryable": False,
            "reconciliation_required": True,
        }
    )
    session_id = ""
    try:
        if config.session_mode == "persistent":
            # Fail before creating a stateful generation when the OS cannot
            # enforce the selected policy. The SDK launch repeats enforcement.
            if config.network_policy != "inherit":
                try:
                    stdio_command(config)
                except McpSessionError as exc:
                    # Narrowing policy must also retire a previous unrestricted
                    # process when the replacement policy cannot be enforced.
                    if exc.code.startswith("mcp_network_policy_") and isinstance(session_scope, str):
                        close_scope(session_scope, server_name=config.name)
                    raise
            async def operation(session):
                if tool_name in RESOURCE_ACTIONS:
                    return await _run_synthetic(session, tool_name, copy.deepcopy(frozen_arguments))
                catalog = _ACTIVE_CATALOG.get()
                if catalog and not await catalog.permits(
                    session, tool_name, expected_contract, confirm_catalog_config
                ):
                    return _CATALOG_STALE
                return await session.call_tool(tool_name, copy.deepcopy(frozen_arguments))

            result, session_id = call_persistent(
                config,
                session_scope,
                tool_name,
                operation,
                _with_session,
                expected_session_id=expected_session_id,
            )
            if result is _CATALOG_STALE:
                return {
                    "success": False, "error_code": "mcp_session_catalog_changed",
                    "execution_status": "not_started", "outcome": "not_started",
                    "retryable": False, "session_id": session_id, "server": config.name,
                    "message": "原会话未确认已授权的工具合同，请重新核对目录和审批。",
                }
        elif expected_session_id is not None:
            raise McpSessionError("mcp_session_lost", expected_session_id)
        elif tool_name in RESOURCE_ACTIONS:
            result = _run_with_reconnect(
                lambda: _with_session(
                    config,
                    lambda session: _run_synthetic(
                        session, tool_name, copy.deepcopy(frozen_arguments)
                    ),
                ),
                config.timeout_seconds,
                retry_safe=safe_read,
            )
        else:
            result = _run_with_reconnect(
                lambda: _with_session(
                    config,
                    lambda session: session.call_tool(tool_name, copy.deepcopy(frozen_arguments)),
                ),
                config.timeout_seconds,
                retry_safe=safe_read,
            )
        error_code = _result_error(result, tool_name)
        structured = _field(result, "structured_content", "structuredContent")
        if not error_code and tool_name in {"mcp_read_resource", "mcp_get_prompt"}:
            try:
                structured = _project_text_result(tool_name, result, frozen_arguments)
            except ValueError:
                return {
                    "success": False,
                    "tool": tool_name,
                    "server": config.name,
                    "content": "",
                    "error_code": "mcp_content_unsupported",
                    "message": "MCP 资源或提示词超出支持的文本回执范围，未交付",
                    "retryable": False,
                    **({"session_id": session_id} if session_id else {}),
                }
        text = _result_text(result)
        if tool_name in {"mcp_list_resources", "mcp_list_prompts"}:
            collection = "resources" if tool_name == "mcp_list_resources" else "prompts"
            if not error_code and _field(result, "next_cursor", "nextCursor") is not None:
                error_code = "mcp_catalog_incomplete"
            structured = None
            text = ""
            if not error_code:
                entries = getattr(result, collection)
                structured = {collection: entries}
                if entries:
                    text = _serialize(structured)
        result_type = _field(result, "result_type", "resultType", "complete")
        blocks = getattr(result, "content", None)
        evidence = {
            **({"result_type": result_type} if result_type != "complete" else {}),
            **(
                {"structured_content": json.loads(_serialize(structured))}
                if structured is not None
                else {}
            ),
            **(
                {"content_blocks": json.loads(_serialize(blocks))}
                if isinstance(blocks, list)
                else {}
            ),
        }
    except McpSessionError as exc:
        lost = exc.code == "mcp_session_lost"
        return {
            "success": False,
            "error_code": exc.code,
            "message": (
                "本地 MCP 网络隔离不可用，服务未启动"
                if exc.code.startswith("mcp_network_policy_")
                else "MCP 原会话已丢失，需核对原操作结果" if lost else "MCP 会话不可用"
            ),
            "outcome": "unknown" if lost else "not_started",
            "retryable": False,
            "reconciliation_required": lost,
            **({"session_id": exc.session_id} if exc.session_id else {}),
        }
    except BOUNDARY_ERRORS as exc:  # The external SDK is an isolated plugin boundary.
        from app.infrastructure.llm.retry_policy import is_transport_error

        if not _retryable_transport_error(exc) and (
            is_transport_error(exc)
            or exc.__cause__ is not None
            and is_transport_error(exc.__cause__)
        ):
            uncertain = {
                "outcome": "unknown",
                "retryable": False,
                "reconciliation_required": True,
            }
        logger.warning("MCP 工具 %s.%s 调用失败：%s", config.name, tool_name, type(exc).__name__)
        return {
            "success": False,
            "error_code": "mcp_call_failed",
            "message": "MCP 工具调用失败",
            "retryable": safe_read and _retryable_transport_error(exc),
            **uncertain,
        }
    return {
        "success": not bool(error_code),
        "tool": tool_name,
        "server": config.name,
        "content": text,
        "message": (
            "目录分页未完成，游标重复或超过读取上限"
            if error_code == "mcp_catalog_incomplete"
            else (text or "MCP 工具未返回有效的完成结果") if error_code else ""
        ),
        **evidence,
        # Keep the public wire aliases while retaining the session's normalized
        # JSON evidence and content blocks for durable browser receipts.
        **(
            {"structuredContent": copy.deepcopy(evidence["structured_content"])}
            if structured is not None
            else {}
        ),
        **({"resultType": result_type} if result_type != "complete" else {}),
        **({"session_id": session_id} if session_id else {}),
        **({"error_code": error_code, **uncertain} if error_code else {}),
    }


def close_session(config: McpServerConfig, session_scope: str) -> int:
    return close_scope(session_scope, server_name=config.name)


__all__ = [
    "McpClientError",
    "McpToolInfo",
    "call_tool",
    "list_tools",
    "close_session",
    "close_scope",
    "close_all_sessions",
]
