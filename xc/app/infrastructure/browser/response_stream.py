"""Bounded response bodies from the same Chromium request and context.

The caller retains request admission, redirect identity and durable write receipts.
No separate HTTP client, browser, credential profile or retry is created here.
"""

from __future__ import annotations

import asyncio
import base64
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from app.infrastructure.browser.target_session import TargetSessions

READ_CHUNK_BYTES = 64 * 1024


def _timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("browser_deadline_exceeded")
    return max(1, remaining * 1000)


class ResponseLimitExceeded(ValueError):
    """The original decoded response exceeds its existing capacity contract."""


class _InitialPopupRequest:
    """The exact paused native request before Playwright can publish its Frame."""

    def __init__(self, owner: BoundedResponses, event: dict[str, Any], target_key: str) -> None:
        self.owner = owner
        self.target_key = target_key
        self.url: str = event["request"]["url"]
        self.method: str = event["request"]["method"]
        self.resource_type: str = event.get("resourceType", "").lower()

    @property
    def frame(self) -> Any:
        raise self.owner.protocol_error(
            "Frame for this navigation request is not available before popup commit"
        )

    def is_navigation_request(self) -> bool:
        return self.resource_type == "document"


class _InitialPopupRoute:
    def __init__(
        self, owner: BoundedResponses, session: Any, event: dict[str, Any], target_key: str
    ) -> None:
        self.request = _InitialPopupRequest(owner, event, target_key)
        self.session = session
        self.event = event

    async def continue_(self) -> None:
        await self.session.send(
            "Fetch.continueRequest",
            {"requestId": self.event["requestId"], "interceptResponse": True},
        )

    async def abort(self, _reason: str) -> None:
        await self.session.send(
            "Fetch.failRequest",
            {"requestId": self.event["requestId"], "errorReason": "BlockedByClient"},
        )


class StreamResponse:
    def __init__(
        self, owner: BoundedResponses, session: Any, event: dict[str, Any], request: Any
    ) -> None:
        self.owner = owner
        self.session = session
        self.event = event
        self.request = request
        self.status = event.get("responseStatusCode", 0)
        self.url: str = event["request"]["url"]
        self.headers = {
            header["name"].lower(): header["value"] for header in event.get("responseHeaders", [])
        }
        self._body: bytes | None = None
        self._handle: str | None = None
        self._resolved = False

    async def body(self) -> bytes:
        if self._body is not None:
            return self._body
        if self.event["request"]["method"] == "HEAD" or self.status in (204, 304):
            self._body = b""
            return self._body
        self.owner.guard()
        result = await self.session.send(
            "Fetch.takeResponseBodyAsStream", {"requestId": self.event["requestId"]}
        )
        self._handle = result["stream"]
        buffer = bytearray()
        total = 0
        try:
            while True:
                self.owner.guard()
                piece = await self.session.send(
                    "IO.read",
                    {
                        "handle": self._handle,
                        "size": min(READ_CHUNK_BYTES, self.owner.limit - total + 1),
                    },
                )
                data = (
                    base64.b64decode(piece["data"], validate=True)
                    if piece.get("base64Encoded")
                    else piece["data"].encode("utf-8")
                )
                total += len(data)
                metrics = self.owner.metrics
                metrics["max_read_chunk_bytes"] = max(metrics["max_read_chunk_bytes"], len(data))
                metrics["max_decoded_read_bytes"] = max(metrics["max_decoded_read_bytes"], total)
                if len(data) > READ_CHUNK_BYTES or total > self.owner.limit:
                    metrics["rejected_responses"] += 1
                    raise ResponseLimitExceeded("browser_response_size_limit")
                buffer.extend(data)
                if piece["eof"]:
                    self._body = bytes(buffer)
                    metrics["completed_responses"] += 1
                    return self._body
        finally:
            await self._close_stream()

    async def _close_stream(self) -> None:
        if self._handle is not None:
            handle, self._handle = self._handle, None
            with suppress(self.owner.protocol_error):
                await self.session.send("IO.close", {"handle": handle})

    async def fulfill(
        self,
        *,
        status: int | None = None,
        headers: dict[str, str] | None = None,
        body: str | bytes | None = None,
    ) -> None:
        self.owner.guard()
        data = (
            await self.body() if body is None else body.encode() if isinstance(body, str) else body
        )
        supplied = (
            [{"name": name, "value": value} for name, value in headers.items()]
            if headers is not None
            else self.event.get("responseHeaders", [])
        )
        no_body = self.event["request"]["method"] == "HEAD" or (status or self.status) in (204, 304)
        if not no_body:
            # The protocol stream is decoded. Preserve repeated Set-Cookie headers,
            # replacing only the representation transport headers for these exact bytes.
            supplied = [
                header
                for header in supplied
                if header["name"].lower()
                not in {"content-encoding", "content-length", "transfer-encoding"}
            ]
            supplied.append({"name": "Content-Length", "value": str(len(data))})
        await self.session.send(
            "Fetch.fulfillRequest",
            {
                "requestId": self.event["requestId"],
                "responseCode": status or self.status,
                "responseHeaders": supplied,
                "body": base64.b64encode(data).decode("ascii"),
            },
        )
        self._resolved = True

    async def abort(self) -> None:
        await self._close_stream()
        if not self._resolved:
            with suppress(self.owner.protocol_error):
                await self.session.send(
                    "Fetch.failRequest",
                    {"requestId": self.event["requestId"], "errorReason": "BlockedByClient"},
                )
            self._resolved = True

    async def dispose(self) -> None:
        await self._close_stream()
        if not self._resolved:
            await self.abort()
        self._body = None


class BoundedResponses:
    def __init__(
        self,
        context: Any,
        *,
        limit: int,
        guard: Callable[[], None],
        handle: Callable[[StreamResponse], Awaitable[None]],
        protocol_error: type[Exception],
        pending_popup: Callable[[], str | None],
        admit: Callable[[Any], Awaitable[None]],
    ) -> None:
        self.context = context
        self.limit = limit
        self.guard = guard
        self.handle = handle
        self.protocol_error = protocol_error
        self.pending_popup = pending_popup
        self.admit = admit
        self.metrics = {
            "limit_bytes": limit,
            "read_chunk_limit_bytes": READ_CHUNK_BYTES,
            "max_read_chunk_bytes": 0,
            "max_decoded_read_bytes": 0,
            "completed_responses": 0,
            "rejected_responses": 0,
        }
        self._sessions: dict[str, tuple[Any, str | None]] = {}
        self._metadata: dict[str, dict[str, Any]] = {}
        self._ready: dict[str, asyncio.Task[None]] = {}
        self._main_requests: dict[str, Any] = {}
        self._page_keys: dict[Any, str] = {}
        self._pending_targets: dict[str, str] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._failure: BaseException | None = None
        self._closed = False
        self._readers = asyncio.Semaphore(2)
        self._target_router: TargetSessions | None = None
        self._context_id: str | None = None
        self._start_lock = asyncio.Lock()
        self._admission_lock = asyncio.Lock()

    def check(self) -> None:
        if self._target_router is not None:
            self._target_router.check()
        if self._failure is not None:
            raise self._failure
        if self._closed:
            raise RuntimeError("browser_response_stream_closed")

    async def start(self) -> None:
        async with self._start_lock:
            self.check()
            if self._target_router is not None:
                return
            browser = self.context.browser
            if browser is None:
                raise RuntimeError("browser_context_unavailable")
            root = await browser.new_browser_cdp_session()
            contexts = (await root.send("Target.getBrowserContexts"))["browserContextIds"]
            # execute_browser_plan owns a fresh browser and exactly this one context.
            if len(contexts) != 1:
                raise ValueError("browser_context_not_isolated")
            self._context_id = contexts[0]
            self._target_router = TargetSessions(
                root,
                self.protocol_error,
                self._target_attached,
                lambda info: info.get("browserContextId") == self._context_id,
            )
            await self._target_router.start()

    def _target_attached(self, info: dict[str, Any], session: Any) -> None:
        task = asyncio.create_task(self._prepare_target(info, session))
        self._track(task)
        if info.get("browserContextId") == self._context_id:
            self._ready[info["targetId"]] = task

    async def _prepare_target(self, info: dict[str, Any], session: Any) -> None:
        if info.get("browserContextId") != self._context_id or info["type"] != "page":
            # No filters or permissions are installed outside the original context.
            await session.resume()
            return
        key = info["targetId"]
        self._metadata[key] = info
        self._sessions[key] = session, None
        session.on("Fetch.requestPaused", lambda event: self._schedule(key, event))
        await session.prepare_response_interception()

    async def prepare_page(self, page: Any) -> None:
        await self.start()
        if page in self._page_keys:
            return
        probe = await self.context.new_cdp_session(page)
        try:
            info = (await probe.send("Target.getTargetInfo"))["targetInfo"]
        finally:
            await probe.detach()
        key = info["targetId"]
        if info.get("browserContextId") != self._context_id or key not in self._ready:
            raise ValueError("browser_target_not_prepared")
        await self._ready[key]
        session, main_id = self._sessions[key]
        if main_id is None:
            tree = await session.send("Page.getFrameTree")
            self._sessions[key] = session, tree["frameTree"]["frame"]["id"]
        self._page_keys[page] = key

    async def _prepare_pending_popup(self, request: Any) -> None:
        alias = self.pending_popup()
        if alias is None or self._context_id is None or self._target_router is None:
            raise ValueError("browser_popup_not_admitted")
        async with self._admission_lock:
            self.guard()
            if self.pending_popup() != alias:
                raise ValueError("browser_popup_target_already_admitted")
            infos = (await self._target_router.root.send("Target.getTargets"))["targetInfos"]
            known = set(self._page_keys.values()) | set(self._pending_targets.values())
            candidates = [
                info
                for info in infos
                if (
                    info["type"] == "page"
                    and info.get("browserContextId") == self._context_id
                    and info.get("openerId") in known
                    and (
                        info["targetId"] not in known
                        or info["targetId"] == self._pending_targets.get(alias)
                    )
                    and info.get("url", "") in ("", "about:blank", request.url)
                )
            ]
            if len(candidates) != 1 or self.pending_popup() != alias:
                raise ValueError("browser_popup_target_ambiguous")
            key = candidates[0]["targetId"]
            if isinstance(request, _InitialPopupRequest) and request.target_key != key:
                raise ValueError("browser_popup_target_mismatch")
            if key not in self._ready:
                raise ValueError("browser_popup_stream_unavailable")
            await self._ready[key]
            previous = self._main_requests.get(key)
            if alias in self._pending_targets and (
                self._pending_targets[alias] != key
                or not isinstance(previous, _InitialPopupRequest)
                or isinstance(request, _InitialPopupRequest)
                or previous.url != request.url
                or previous.method != request.method
            ):
                raise ValueError("browser_popup_target_already_admitted")
            self._pending_targets[alias] = key
            self._main_requests[key] = request

    async def prepare_request(self, request: Any) -> None:
        try:
            frame = request.frame
        except self.protocol_error as error:
            if not request.is_navigation_request() or not str(error).startswith(
                "Frame for this navigation request is not available"
            ):
                raise
            await self._prepare_pending_popup(request)
            return
        page = frame.page
        await self.prepare_page(page)
        key = self._page_keys[page]
        if request.is_navigation_request() and frame is page.main_frame:
            pending = self._main_requests.get(key)
            if pending is not None and pending is not request:
                raise ValueError("browser_concurrent_main_navigation")
            self._main_requests[key] = request

    def _track(self, task: asyncio.Task[None]) -> None:
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    def _schedule(self, key: str, event: dict[str, Any]) -> None:
        if not self._closed:
            self._track(asyncio.create_task(self._dispatch(key, event)))

    def _finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            self._failure = error

    async def _dispatch(self, key: str, event: dict[str, Any]) -> None:
        session, main_id = self._sessions[key]
        if "responseStatusCode" not in event and "responseErrorReason" not in event:
            if (
                main_id is None
                and event.get("resourceType") == "Document"
                and key not in self._main_requests
            ):
                # With rel=opener Chromium may start the first popup request before
                # Playwright installs context routing. Run the very same original
                # admission function on that exact paused native request first.
                await self.admit(_InitialPopupRoute(self, session, event, key))
            else:
                self.guard()
                await session.send("Fetch.continueRequest", {"requestId": event["requestId"]})
            return
        pending = self._main_requests.get(key)
        if main_id is None and event.get("resourceType") == "Document":
            if (
                pending is None
                or event["request"]["url"] != pending.url
                or event["request"]["method"] != pending.method
            ):
                raise ValueError("browser_popup_response_mismatch")
            main_id = event["frameId"]
            self._sessions[key] = session, main_id
        request = (
            pending
            if (event.get("frameId") == main_id and event.get("resourceType") == "Document")
            else None
        )
        response = StreamResponse(self, session, event, request)
        try:
            async with self._readers:
                await self.handle(response)
        finally:
            await response.dispose()
            if request is not None and self._main_requests.get(key) is request:
                del self._main_requests[key]

    async def close(self) -> None:
        self._closed = True
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._target_router is not None:
            await self.context.close()
            await self._target_router.stop()
        self._sessions.clear()
        self._metadata.clear()
        self._ready.clear()
        self._main_requests.clear()
        self._pending_targets.clear()
        self._page_keys.clear()
