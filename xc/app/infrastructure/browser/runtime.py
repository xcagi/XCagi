"""Thin Playwright adapter; task authorization and durable receipts belong to the caller.

Origins are operator-approved network destinations, not an operating-system sandbox.
The caller owns the artifact directory and must persist it before deleting the worker.
"""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import re
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args
from uuid import uuid4

from app.domain.browser_contract import (
    BrowserAction,
    BrowserConfirm,
    BrowserObserve,
    UnsupportedDownloadCount,
    validate_download_count,
)
from app.domain.browser_policy import canonical_origin, css_selector, locator_strategy
from app.domain.browser_policy import receipt_url as _receipt_url
from app.domain.browser_receipt import download_display_name
from app.infrastructure.browser.locators import resolve_locator as _locator
from app.infrastructure.browser.navigation import (
    EMPTY_NAVIGATION_RESPONSE,
    ExplicitGetNavigation,
    UnconfirmedRedirect,
    same_navigation_target,
)
from app.infrastructure.browser.snapshot import (
    SCREENSHOT_MASK_SELECTOR,
    observation_snapshot,
    redacted_page_snapshot,
)

if TYPE_CHECKING:
    from playwright.async_api import Browser, BrowserContext, Page

MAX_ARTIFACT_BYTES = 25 * 1024 * 1024
MAX_SNAPSHOT_CHARS = 30_000
ACTIONS = frozenset(get_args(BrowserAction))


class BrowserPolicyError(ValueError):
    """A browser destination is outside the operator's approved origins."""


def _record_route_failure(
    result: dict[str, Any],
    exc: Exception,
    *,
    fetching: bool,
    playwright_timeout: type[Exception],
    playwright_error: type[Exception],
) -> None:
    if isinstance(exc, BrowserPolicyError):
        kind = "policy_denied"
    elif fetching and isinstance(exc, (TimeoutError, playwright_timeout)):
        kind = "fetch_timeout"
    elif fetching and isinstance(exc, (OSError, playwright_error)):
        kind = "fetch_failed"
    else:
        kind = "unknown"
    diagnostic = result.setdefault(
        "network_diagnostics", {"phase": "route", "counts": {}, "truncated": False}
    )
    counts = diagnostic["counts"]
    if counts.get(kind, 0) >= 100:
        diagnostic["truncated"] = True
    else:
        counts[kind] = counts.get(kind, 0) + 1


def _origin(url: str) -> str:
    try:
        return canonical_origin(url)
    except (ValueError, UnicodeError):
        raise BrowserPolicyError("unsupported_browser_destination") from None


def _timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("browser_deadline_exceeded")
    return max(1, remaining * 1000)


async def _check_response_size(response: Any, deadline: float) -> None:
    """Bound forwarding, not the Playwright driver's already-buffered fetch."""
    size = response.headers.get("content-length")
    if size is not None:
        value = size.strip()
        if not value.isascii() or not value.isdecimal():
            raise BrowserPolicyError("browser_response_size_limit")
        digits = value.lstrip("0") or "0"
        if len(digits) > len(str(MAX_ARTIFACT_BYTES)) or int(digits) > MAX_ARTIFACT_BYTES:
            raise BrowserPolicyError("browser_response_size_limit")
    # APIResponse.body reads this exact response; do not issue a second request.
    async with asyncio.timeout(_timeout(deadline) / 1000):
        decoded = await response.body()
    if not isinstance(decoded, bytes) or len(decoded) > MAX_ARTIFACT_BYTES:
        raise BrowserPolicyError("browser_response_size_limit")
    _timeout(deadline)


def _validate_checks(checks: Any, *, required: bool = False, tabs: set[str] | None = None) -> None:
    if not isinstance(checks, list) or not int(required) <= len(checks) <= 30:
        raise ValueError("browser_verification_required")
    for check in checks:
        if not isinstance(check, dict) or check.get("kind") not in {
            "text",
            "value",
            "visible",
            "checked",
            "url",
        }:
            raise ValueError("invalid_browser_verification")
        if tabs is not None and check.get("tab", "main") not in tabs:
            raise ValueError("browser_tab_not_declared")
        if check.get("frame") is not None:
            if check["kind"] == "url":
                raise ValueError("url_check_cannot_select_frame")
            css_selector(check["frame"])
        if check["kind"] != "url" and not isinstance(check.get("locator"), dict):
            raise ValueError("browser_verification_locator_required")
        if check["kind"] != "url":
            locator_strategy(check["locator"])
        if check["kind"] == "visible":
            if check.get("expected", "true") not in {"true", "false"}:
                raise ValueError("visibility_expectation_requires_boolean_text")
        elif check["kind"] == "checked":
            if check.get("expected") not in {"true", "false"}:
                raise ValueError("checked_expectation_requires_boolean_text")
        elif not isinstance(check.get("expected"), str):
            raise ValueError("verification_expectation_requires_text")


def _validate(plan: dict[str, Any]) -> None:
    if plan.get("direct_attachment"):
        from app.domain.browser_contract import BrowserAttachment

        if plan.get("observe") or plan.get("direct_attachment") is not True:
            raise ValueError("download_requires_execute")
        BrowserAttachment.model_validate({k: v for k, v in plan.items() if k != "observe"})
        return
    if "query" in plan:
        if not plan.get("observe"):
            raise ValueError("query_requires_observe")
        BrowserObserve.model_validate({"url": plan.get("url"), "query": plan["query"]})
    steps = plan.get("steps", [])
    if not isinstance(steps, list) or len(steps) > 30:
        raise ValueError("invalid_browser_steps")
    if plan.get("observe"):
        if steps:
            raise ValueError("observation_cannot_execute_steps")
    tabs = {"main"}
    for step in steps:
        if (
            not isinstance(step, dict)
            or step.get("action") not in ACTIONS
            or not isinstance(step.get("locator"), dict)
        ):
            raise ValueError("invalid_browser_action")
        validate_download_count(step)
        locator_strategy(step["locator"])
        if step.get("frame") is not None:
            css_selector(step["frame"])
        if step.get("tab", "main") not in tabs:
            raise ValueError("browser_tab_not_declared")
        opened = step.get("open_tab")
        if opened is not None:
            if (
                step["action"] != "click"
                or not isinstance(opened, str)
                or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", opened)
                or opened in tabs
                or len(tabs) >= 8
            ):
                raise ValueError("invalid_browser_popup_tab")
            tabs.add(opened)
        if "chooser_origin" in step:
            if step["action"] != "upload" or step.get("frame") or opened or step.get("confirm"):
                raise ValueError("invalid_file_chooser_scope")
            canonical_origin(step["chooser_origin"], configured=True)
        if step.get("confirm") is not None:
            if step["action"] != "click" or step.get("frame") or step.get("open_tab"):
                raise ValueError("unexpected_browser_confirm")
            BrowserConfirm.model_validate(step["confirm"])
        _validate_checks(step.get("verify", []), tabs=tabs)
        if step["action"] == "upload":
            files = step.get("files", [])
            if not isinstance(files, list) or not files:
                raise ValueError("upload_requires_resolved_files")
            for file in files:
                if not isinstance(file, dict) or not isinstance(file.get("buffer"), bytes):
                    raise ValueError("upload_requires_resolved_bytes")
                name = file.get("name", "")
                if not name or "/" in name or "\\" in name:
                    raise ValueError("invalid_upload_name")
            if sum(len(file["buffer"]) for file in files) > MAX_ARTIFACT_BYTES:
                raise ValueError("upload_too_large")
    if not plan.get("observe"):
        _validate_checks(plan.get("verify"), required=True, tabs=tabs)


def _artifact(path: Path, artifacts: list[dict[str, Any]]) -> dict[str, Any]:
    size = path.stat().st_size
    if size <= 0 or size + sum(item["size"] for item in artifacts) > MAX_ARTIFACT_BYTES:
        path.unlink(missing_ok=True)
        raise ValueError("artifact_size_limit")
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(128 * 1024), b""):
            digest.update(chunk)
    return {
        "path": str(path),
        "name": path.name,
        "size": size,
        "mime_type": mimetypes.guess_type(path.name)[0] or "application/octet-stream",
        "sha256": digest.hexdigest(),
    }


async def execute_browser_plan(
    plan: dict[str, Any],
    *,
    artifact_dir: Path,
    allowed_origins: frozenset[str],
    deadline_monotonic: float,
    executable_path: str | None = None,
    before_action: Callable[[], None] | None = None,
    recheck_upload: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Execute once, verify explicitly, and release this run's isolated context.

    Never replay failed writes. After an attempted action any failure is uncertain.
    Cancellation propagates after cleanup; the caller's durable ledger owns recovery.
    No model-provided script, local filename, credential profile, or browser flags run.
    """
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError
    from playwright.async_api import async_playwright, expect

    result: dict[str, Any] = {
        "success": False,
        "outcome": "failed",
        "verified": False,
        "retryable": False,
        "reconciliation_required": False,
        "steps": [],
        "verification": [],
        "artifacts": [],
    }
    attempted = False
    browser: Browser | None = None
    context: BrowserContext | None = None
    page: Page | None = None
    blocked: set[str] = set()
    tabs: dict[str, Page] = {}
    opening_tab: str | None = "main"
    crashed = False
    active_confirm: tuple[Any, dict, dict] | None = None
    dialog_blocked = False
    chooser_page: Page | None = None
    chooser_event: Any = None
    navigation: ExplicitGetNavigation | None = None
    planned_steps = plan.get("steps", [])
    watches_downloads = isinstance(planned_steps, list) and any(
        step.get("action") == "download" for step in planned_steps if isinstance(step, dict)
    )
    active_download: tuple[int, Page] | None = None
    observed_steps: set[int] = set()
    ambiguous_steps: set[int] = set()
    unbound_download = False

    def require_allowed(url: str) -> None:
        if _origin(url) not in allowed:
            raise BrowserPolicyError("browser_origin_not_allowed")

    def check_network(tab: str | None = None) -> Page:
        if blocked:
            raise BrowserPolicyError("browser_network_blocked")
        active = page if tab is None else tabs.get(tab)
        if crashed or active is None or active.is_closed():
            raise RuntimeError("browser_page_unavailable")
        require_allowed(active.url)
        return active

    async def verify(checks: list[dict[str, Any]]) -> list[dict[str, str]]:
        from app.domain.browser_receipt import observed_assertion

        receipts = []
        for check in checks:
            active_page = check_network(check.get("tab", "main"))
            timeout = _timeout(deadline_monotonic)
            kind = check["kind"]
            if kind == "url":
                await expect(active_page).to_have_url(check["expected"], timeout=timeout)
                actual = active_page.url
            else:
                locator = _locator(active_page, check["locator"], check.get("frame"))
                if kind == "visible":
                    visibility = (
                        "to_be_hidden" if check.get("expected") == "false" else "to_be_visible"
                    )
                    await getattr(expect(locator), visibility)(timeout=timeout)
                    actual = await locator.is_visible(timeout=timeout)
                elif kind == "checked":
                    await expect(locator).to_be_checked(
                        checked=check["expected"] == "true", timeout=timeout
                    )
                    actual = await locator.is_checked(timeout=_timeout(deadline_monotonic))
                else:
                    await getattr(expect(locator), f"to_have_{kind}")(
                        check["expected"],
                        timeout=timeout,
                    )
                    actual = await getattr(
                        locator, "text_content" if kind == "text" else "input_value"
                    )(timeout=timeout)
            receipt = observed_assertion(check, actual)
            if receipt["status"] != "passed":
                raise AssertionError("browser postcondition changed during observation")
            receipts.append(receipt)
        return receipts

    async def save_download(download: Any, source: dict) -> None:
        suffix = Path(download.suggested_filename).suffix
        if not re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix):
            suffix = ".bin"
        path = artifact_dir / f"download-{uuid4().hex}{suffix}"
        await download.save_as(path)
        artifact = _artifact(path, result["artifacts"])
        artifact["download"] = {
            **source,
            "display_name": download_display_name(download.suggested_filename, path.name),
        }
        result["artifacts"].append(artifact)

    direct = plan.get("direct_attachment") is True
    attachment_response = False

    async def route_request(route: Any) -> None:
        nonlocal attempted, attachment_response
        response = None
        fetching = False
        already_blocked = bool(blocked or crashed)
        try:
            if already_blocked:
                raise BrowserPolicyError("browser_network_blocked")
            require_allowed(route.request.url)
            if direct:
                request = route.request
                if (
                    attempted
                    or before_action is None
                    or request.method != "GET"
                    or page is None
                    or request.frame != page.main_frame
                    or not request.is_navigation_request()
                    or not same_navigation_target(request.url, plan["url"])
                ):
                    raise BrowserPolicyError("attachment_navigation_mismatch")
                before_action()
                attempted = True
            if plan.get("observe") and route.request.method not in {"GET", "HEAD"}:
                raise BrowserPolicyError("observation_cannot_write")
            if route.request.method not in {"GET", "HEAD", "OPTIONS"}:
                if before_action is not None:
                    before_action()
                attempted = True
            timeout = _timeout(deadline_monotonic)
            fetching = True
            response = await route.fetch(max_redirects=0, max_retries=0, timeout=timeout)
            fetching = False
            if direct:
                disposition = (
                    response.headers.get("content-disposition", "")
                    .partition(";")[0]
                    .strip()
                    .lower()
                )
                if (
                    response.status != 200
                    or disposition != "attachment"
                    or not same_navigation_target(response.url, plan["url"])
                ):
                    raise BrowserPolicyError("attachment_response_required")
                attachment_response = True
            if 300 <= response.status < 400 and response.headers.get("location"):
                _timeout(deadline_monotonic)
                if (
                    blocked
                    or crashed
                    or navigation is None
                    or page is None
                    or not navigation.intercept(
                        route.request,
                        page.main_frame,
                        response.status,
                        response.headers["location"],
                    )
                ):
                    raise BrowserPolicyError("browser_redirect_blocked")
                await route.fulfill(**EMPTY_NAVIGATION_RESPONSE)
                return
            await _check_response_size(response, deadline_monotonic)
            if blocked or crashed:
                raise BrowserPolicyError("browser_network_blocked")
            await route.fulfill(response=response)
        except (
            BrowserPolicyError,
            ValueError,
            PlaywrightError,
            TimeoutError,
            OSError,
            RuntimeError,
        ) as exc:
            # Cascading aborts are not independent evidence of a policy rejection.
            if not already_blocked:
                _record_route_failure(
                    result,
                    exc,
                    fetching=fetching,
                    playwright_timeout=PlaywrightTimeoutError,
                    playwright_error=PlaywrightError,
                )
            blocked.add("request_denied_or_failed")
            with suppress(PlaywrightError):
                await route.abort("blockedbyclient")
        finally:
            if response is not None:
                with suppress(PlaywrightError):
                    await response.dispose()

    async def block_websocket(socket: Any) -> None:
        blocked.add("websocket_denied")
        await socket.close(code=1008, reason="browser_policy")

    async def handle_dialog(dialog: Any) -> None:
        nonlocal dialog_blocked
        active = active_confirm
        matched = False
        if active is not None:
            expected_page, spec, receipt = active
            if "dialog" not in receipt and not dialog_blocked:
                try:
                    matched = (
                        dialog.type == "confirm"
                        and dialog.page is expected_page
                        and len(expected_page.frames) == 1
                        and not blocked
                        and not crashed
                        and _origin(expected_page.url)
                        == canonical_origin(spec["origin"], configured=True)
                        and hashlib.sha256(dialog.message.encode()).hexdigest()
                        == spec["message_sha256"]
                    )
                    _timeout(deadline_monotonic)
                    if matched and before_action is not None:
                        before_action()
                        _timeout(deadline_monotonic)
                    else:
                        matched = False
                except (ValueError, OSError, TimeoutError, RuntimeError):
                    matched = False
            if "dialog" in receipt:
                receipt["additional_dialog_blocked"] = True
            else:
                receipt["dialog"] = {
                    "type": dialog.type,
                    "matched": matched,
                    "decision": spec["decision"] if matched else "dismiss",
                }
        if not matched:
            dialog_blocked = True
            blocked.add("browser_dialog_blocked")
        try:
            if matched and active is not None and active[1]["decision"] == "accept":
                await dialog.accept()
            else:
                await dialog.dismiss()
        except PlaywrightError:
            dialog_blocked = True
            blocked.add("browser_dialog_blocked")

    def watch_page(new_page: Any) -> None:
        nonlocal opening_tab
        if opening_tab is None:
            blocked.add("unexpected_browser_tab")
        else:
            tabs[opening_tab] = new_page
            opening_tab = None

        def on_crash(*_args: Any) -> None:
            nonlocal crashed
            crashed = True

        def on_chooser(event: Any) -> None:
            nonlocal chooser_event
            if new_page is not chooser_page or chooser_event is not None:
                blocked.add("unexpected_file_chooser")
            else:
                chooser_event = event

        def on_download(_event: Any) -> None:
            nonlocal unbound_download
            if active_download is None or active_download[1] is not new_page:
                unbound_download = True
                return
            index = active_download[0]
            if index in observed_steps:
                ambiguous_steps.add(index)
            observed_steps.add(index)

        new_page.on("crash", on_crash)
        new_page.on("filechooser", on_chooser)
        if watches_downloads:
            new_page.on("download", on_download)

        async def navigated(frame: Any) -> None:
            if frame == new_page.main_frame and frame.url != "about:blank":
                try:
                    require_allowed(frame.url)
                except (BrowserPolicyError, ValueError):
                    blocked.add("navigation_denied")
                    with suppress(PlaywrightError):
                        await new_page.close()

        new_page.on("framenavigated", navigated)

    try:
        _validate(plan)
        allowed = frozenset(_origin(origin) for origin in allowed_origins)
        require_allowed(plan["url"])
        artifact_dir.mkdir(parents=True, exist_ok=True)
        async with async_playwright() as playwright:
            try:
                async with asyncio.timeout(_timeout(deadline_monotonic) / 1000):
                    browser = await playwright.chromium.launch(
                        headless=True,
                        chromium_sandbox=True,
                        executable_path=executable_path,
                        timeout=_timeout(deadline_monotonic),
                    )
                    context = await browser.new_context(
                        accept_downloads=True,
                        service_workers="block",
                    )
                    await context.route("**/*", route_request)
                    await context.route_web_socket("**/*", block_websocket)
                    context.on("dialog", handle_dialog)
                    context.on("page", watch_page)
                    page = await context.new_page()
                    if tabs.get("main") is not page:
                        raise RuntimeError("browser_main_tab_unavailable")
                    if direct:
                        # A real browser attachment aborts DOM navigation. Only the intercepted
                        # response and matching browser download event can attest that outcome.
                        try:
                            async with page.expect_download(
                                timeout=_timeout(deadline_monotonic)
                            ) as event:
                                try:
                                    await page.goto(
                                        plan["url"], timeout=_timeout(deadline_monotonic)
                                    )
                                except PlaywrightError:
                                    if blocked or not attachment_response:
                                        raise
                            download = await event.value
                            if (
                                not attachment_response
                                or blocked
                                or crashed
                                or page.is_closed()
                                or not same_navigation_target(download.url, plan["url"])
                            ):
                                raise BrowserPolicyError("attachment_event_mismatch")
                            before_action()
                            await save_download(download, {"source": "direct_attachment"})
                            before_action()
                            _timeout(deadline_monotonic)
                            if blocked or crashed:
                                raise BrowserPolicyError("attachment_navigation_failed")
                            result.update(
                                success=True,
                                outcome="succeeded",
                                verified=True,
                                url=_receipt_url(plan["url"]),
                            )
                            return result
                        finally:
                            if not result["success"]:
                                result["artifacts"].clear()
                    navigation = ExplicitGetNavigation(plan["url"])
                    try:
                        while True:
                            response = await page.goto(
                                navigation.url,
                                wait_until="domcontentloaded",
                                timeout=_timeout(deadline_monotonic),
                            )
                            check_network()
                            if not navigation.advance(response):
                                break
                    except UnconfirmedRedirect as exc:
                        raise BrowserPolicyError("browser_redirect_blocked") from exc
                    finally:
                        navigation = None
                    if plan.get("observe"):
                        snapshot = await redacted_page_snapshot(
                            page, timeout=_timeout(deadline_monotonic)
                        )
                        check_network()
                        result.update(
                            **observation_snapshot(
                                snapshot, plan.get("query"), max_chars=MAX_SNAPSHOT_CHARS
                            ),
                            form_values_redacted=True,
                        )
                    else:
                        for index, step in enumerate(plan.get("steps", [])):
                            active_download = None
                            page = check_network(step.get("tab", "main"))
                            timeout = _timeout(deadline_monotonic)
                            action = step["action"]
                            locator = _locator(page, step["locator"], step.get("frame"))
                            trigger = None
                            if "chooser_origin" in step:
                                trigger = await locator.element_handle(timeout=timeout)
                                check_network(step.get("tab", "main"))
                            receipt = {"index": index, "action": action, "status": "running"}
                            if "tab" in step:
                                receipt["tab"] = step["tab"]
                            result["steps"].append(receipt)
                            if before_action is not None:
                                before_action()
                            attempted = True
                            if action == "download":
                                active_download = (index, page)
                                async with page.expect_download(timeout=timeout) as pending:
                                    await locator.click(timeout=timeout)
                                download = await pending.value
                                await save_download(
                                    download, {"step_index": index, "tab": step.get("tab", "main")}
                                )
                            elif action == "upload":
                                files = [
                                    {
                                        "name": file["name"],
                                        "mimeType": file.get(
                                            "mime_type", "application/octet-stream"
                                        ),
                                        "buffer": file["buffer"],
                                    }
                                    for file in step["files"]
                                ]
                                if "chooser_origin" not in step:
                                    await locator.set_input_files(files, timeout=timeout)
                                else:
                                    origin = canonical_origin(
                                        step["chooser_origin"], configured=True
                                    )
                                    if (
                                        before_action is None
                                        or recheck_upload is None
                                        or _origin(page.url) != origin
                                    ):
                                        raise BrowserPolicyError("file_chooser_scope_mismatch")
                                    chooser_event = None
                                    chooser_page = page
                                    try:
                                        async with page.expect_file_chooser(
                                            timeout=timeout
                                        ) as pending:
                                            await trigger.click(timeout=timeout)
                                        chooser = await pending.value
                                        frame = await chooser.element.owner_frame()
                                        active = check_network(step.get("tab", "main"))
                                        if (
                                            chooser is not chooser_event
                                            or chooser.page is not active
                                            or frame != active.main_frame
                                            or _origin(active.url) != origin
                                        ):
                                            raise BrowserPolicyError(
                                                "file_chooser_identity_mismatch"
                                            )
                                        recheck_upload(index)
                                        before_action()
                                        await chooser.set_files(
                                            files, timeout=_timeout(deadline_monotonic)
                                        )
                                    finally:
                                        chooser_page = None
                            elif action == "click" and step.get("open_tab") is not None:
                                alias = step["open_tab"]
                                opening_tab = alias
                                try:
                                    async with page.expect_popup(timeout=timeout) as pending:
                                        await locator.click(timeout=timeout)
                                    popup = await pending.value
                                    if tabs.get(alias) is not popup:
                                        raise RuntimeError("browser_popup_identity_mismatch")
                                    await popup.wait_for_load_state(
                                        "domcontentloaded", timeout=_timeout(deadline_monotonic)
                                    )
                                    page = check_network(alias)
                                    receipt["opened_tab"] = alias
                                finally:
                                    opening_tab = None
                            elif action == "click":
                                spec = step.get("confirm")
                                if spec:
                                    if (
                                        before_action is None
                                        or len(page.frames) != 1
                                        or _origin(page.url)
                                        != canonical_origin(spec["origin"], configured=True)
                                    ):
                                        raise BrowserPolicyError("browser_confirm_scope_mismatch")
                                    active_confirm = (page, spec, receipt)
                                try:
                                    await locator.click(timeout=timeout)
                                finally:
                                    active_confirm = None
                                if spec and not receipt.get("dialog", {}).get("matched"):
                                    dialog_blocked = True
                                    raise BrowserPolicyError("browser_confirm_not_observed")
                            elif action in {"hover", "dblclick"}:
                                await getattr(locator, action)(timeout=timeout)
                            elif action == "select":
                                await locator.select_option(step["value"], timeout=timeout)
                            elif action == "check":
                                await locator.set_checked(step["value"], timeout=timeout)
                            else:
                                await getattr(locator, action)(step["value"], timeout=timeout)
                            if action in {"click", "dblclick"} and any(
                                "chooser_origin" in candidate for candidate in plan["steps"]
                            ):
                                # Chromium delivers native chooser events asynchronously after a click.
                                # Finish a renderer task before admitting another approved action.
                                await page.evaluate(
                                    "() => new Promise(done => setTimeout(done, 0))"
                                )
                            check_network()
                            receipt["verification"] = await verify(step.get("verify", []))
                            receipt["status"] = "completed"
                        result["verification"] = await verify(plan["verify"])
                        result["verified"] = True
                    check_network()
                    title = await page.title()
                    check_network()
                    result.update(
                        success=True,
                        outcome="observed" if plan.get("observe") else "succeeded",
                        url=_receipt_url(page.url),
                        title=title,
                    )
            finally:
                if result["success"] and plan.get("screenshot"):
                    try:
                        active = check_network()
                        path = artifact_dir / f"screenshot-{uuid4().hex}.png"
                        await active.screenshot(
                            path=path,
                            full_page=False,
                            mask=[active.locator(SCREENSHOT_MASK_SELECTOR)],
                            timeout=min(_timeout(deadline_monotonic), 2000),
                        )
                        check_network()
                        result["artifacts"].append(_artifact(path, result["artifacts"]))
                    except (PlaywrightError, TimeoutError, ValueError, OSError, RuntimeError):
                        from app.domain.browser_receipt import mark_delivery_incomplete

                        mark_delivery_incomplete(result, "browser_screenshot_unavailable")
                for owned in (context, browser):
                    if owned is not None:
                        with suppress(PlaywrightError, TimeoutError):
                            await asyncio.wait_for(owned.close(), timeout=2)
                if unbound_download or ambiguous_steps:
                    from app.domain.browser_receipt import mark_delivery_incomplete

                    # Multiple native events in one action window have no confirmed winner.
                    # An event outside its approved page/window cannot be assigned to any step.
                    result["artifacts"] = [
                        artifact
                        for artifact in result["artifacts"]
                        if "download" not in artifact
                        or (
                            not unbound_download
                            and artifact["download"].get("step_index") not in ambiguous_steps
                        )
                    ]
                    mark_delivery_incomplete(result, "browser_attachment_unconfirmed")
                    result["verified"] = False
            if blocked:
                raise BrowserPolicyError("browser_network_blocked")
            if crashed:
                raise RuntimeError("browser_page_unavailable")
    except (
        BrowserPolicyError,
        ValueError,
        KeyError,
        TypeError,
        OSError,
        RuntimeError,
        PlaywrightError,
        TimeoutError,
        AssertionError,
    ) as exc:
        if isinstance(exc, UnsupportedDownloadCount):
            code = "browser_multi_download_unsupported"
        elif dialog_blocked:
            code = "browser_dialog_blocked"
        elif isinstance(exc, BrowserPolicyError) or blocked:
            code = "browser_policy_denied"
        elif isinstance(exc, (TimeoutError, PlaywrightTimeoutError)):
            code = "browser_timeout"
        elif isinstance(exc, AssertionError):
            code = "browser_verification_failed"
        elif isinstance(exc, (ValueError, KeyError, TypeError)):
            code = "invalid_browser_plan"
        else:
            code = "browser_execution_failed"
        result.update(
            success=False,
            verified=False,
            error_code=code,
            outcome="unknown" if attempted else "failed",
            reconciliation_required=attempted,
        )
        if result["steps"] and result["steps"][-1]["status"] == "running":
            result["steps"][-1]["status"] = result["outcome"]
    return result
