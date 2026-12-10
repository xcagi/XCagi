"""Relay task admission, owned worker cleanup and completion reporting."""

from __future__ import annotations

import base64
import logging
import os
from _thread import LockType
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import httpx

from app.application.desktop_relay import e2ee
from app.application.desktop_relay.messages import _BLOCKED_STATUSES, _FAILED_STATUSES
from app.application.desktop_relay.protocols import (
    ApiUrlCall,
    CompletionCall,
    ConditionalConfigUpdate,
    HttpClient,
    HttpClientFactory,
    JsonObject,
    ReadConfig,
    RelayBinding,
    StopSignal,
    WorkerFactory,
)
from app.utils.operational_errors import BOUNDARY_ERRORS, RECOVERABLE_ERRORS


def _valid_result_envelope(value: object) -> bool:
    if not isinstance(value, dict) or not e2ee.is_envelope(value, require_epk=False):
        return False
    try:
        nonce = base64.b64decode(value["nonce"], validate=True)
        ciphertext = base64.b64decode(value["ct"], validate=True)
    except ValueError:
        return False
    return len(nonce) == 12 and len(ciphertext) >= 16


@dataclass(frozen=True)
class PollingPorts:
    read_config: ReadConfig
    update_config: ConditionalConfigUpdate
    update_receipt: Callable[[RelayBinding, str, JsonObject | None, JsonObject | None], bool]
    update_receipts: Callable[
        [RelayBinding, dict[str, tuple[JsonObject | None, JsonObject | None]]], set[str]
    ]
    base_url: Callable[[], str]
    api_url: ApiUrlCall
    http_client: HttpClientFactory
    timeout: Callable[[], float]
    now: Callable[[], float]
    monotonic: Callable[[], float]
    state_lock: Callable[[], LockType]
    stop_signal: Callable[[], StopSignal]
    inflight: Callable[[], set[str]]
    inflight_lock: Callable[[], LockType]
    max_concurrent: Callable[[], int]
    create_worker: WorkerFactory
    complete_task: Callable[[], CompletionCall]
    execute_task: Callable[[JsonObject], JsonObject]


@dataclass
class _PollConnection:
    stack: ExitStack
    identity: tuple[RelayBinding, str, str, float] | None = None
    client: HttpClient | None = None

    def discard(self) -> None:
        self.identity = self.client = None
        self.stack.close()


class RelayTaskDelivery:
    def __init__(self, ports: PollingPorts, logger: logging.Logger) -> None:
        self.ports = ports
        self.logger = logger
        self._polling = False
        self._claims: dict[str, object] = {}
        self._connection: ContextVar[_PollConnection | None] = ContextVar(
            "relay_poll_connection", default=None
        )

    @contextmanager
    def poll_session(self) -> Iterator[None]:
        """Only the running poll loop owns a reusable connection."""
        with ExitStack() as stack:
            token = self._connection.set(_PollConnection(stack))
            try:
                yield
            finally:
                self._connection.reset(token)

    def _discard_poll_connection(self) -> None:
        connection = self._connection.get()
        if connection is not None:
            connection.discard()

    @contextmanager
    def _poll_client(self, binding: RelayBinding, config: JsonObject) -> Iterator[HttpClient]:
        timeout = self.ports.timeout()
        connection = self._connection.get()
        if connection is None:
            with self.ports.http_client(timeout) as client:
                yield client
            return
        identity = (
            binding,
            str(config.get("mobile_user_id") or ""),
            str(config.get("mobile_username") or ""),
            timeout,
        )
        if connection.client is None or identity != connection.identity:
            connection.discard()
            connection.client = connection.stack.enter_context(self.ports.http_client(timeout))
            connection.identity = identity
        client = connection.client
        try:
            yield client
        except BaseException:
            connection.discard()
            raise
        finally:
            # Each poll authenticates with the current binding in its JSON body.
            # Preserve the stateless cookie behaviour of the former one-shot client.
            client.cookies.clear()

    def poll_once(self) -> None:
        with self.ports.state_lock():
            if self._polling or self.ports.stop_signal().is_set():
                return
            self._polling = True
        try:
            self._fetch_tasks()
        finally:
            with self.ports.state_lock():
                self._polling = False

    def _receipt_rows(self, config: JsonObject) -> JsonObject | None:
        rows = config.get("pending_result_receipts")
        if rows is None:
            return {}
        if not isinstance(rows, dict):
            self.logger.warning("mobile relay receipt queue malformed; new tasks blocked")
            return None
        return rows

    def _valid_receipts(self, rows: JsonObject) -> dict[str, JsonObject]:
        valid = {}
        for task_id, row in rows.items():
            if isinstance(row, dict):
                state = row.get("state")
                if state in ("expired", "binding_unavailable") and "result" not in row:
                    continue
                timestamps = (row.get("created_at"), row.get("last_attempt", 0))
                if (
                    state in ("pending", "receipt_mismatch", "reconciliation_required")
                    and type(row.get("owner")) is int and row["owner"] > 0
                    and isinstance(row.get("status"), str) and row["status"].strip()
                    and all(type(t) in (int, float) and 0 <= t <= 2**63 - 1 for t in timestamps)
                    and _valid_result_envelope(row.get("result"))
                ):
                    valid[task_id] = row
                    continue
            self.logger.warning("mobile relay receipt malformed; reconciliation required")
        return valid

    def _fetch_tasks(self) -> None:
        config = self.ports.read_config()
        binding = RelayBinding.from_config(config, self.ports.base_url())
        if not binding.valid:
            self._discard_poll_connection()
            return
        rows = self._receipt_rows(config)
        self._stop_receipts(
            binding,
            {
                task_id: receipt
                for task_id, receipt in self._valid_receipts(rows or {}).items()
                if "result" in receipt and self._receipt_expired(receipt)
            },
            "expired",
        )
        with self.ports.inflight_lock():
            free = max(0, self.ports.max_concurrent() - len(self.ports.inflight()))
        if rows is None:
            free = 0
        # A busy desktop is still online; zero capacity renews the same lease
        # without asking the relay to claim any tasks.
        with self._poll_client(binding, config) as client:
            response = client.post(
                self.ports.api_url("/api/mobile/v1/relay/desktop/poll", binding.base_url),
                json={
                    "relay_id": binding.relay_id,
                    "desktop_token": binding.desktop_token,
                    "max_tasks": free,
                },
            )
            if response.status_code in {401, 403, 404}:
                self._stop_receipts(
                    binding,
                    {
                        task_id: receipt
                        for task_id, receipt in self._valid_receipts(rows or {}).items()
                        if receipt.get("state") == "pending"
                    },
                    "binding_unavailable",
                )
                if response.status_code == 404:
                    self._discard_poll_connection()
                    return
            response.raise_for_status()
            body = response.json()
            data = body.get("data") if isinstance(body, dict) else {}
            tasks = data.get("tasks") if isinstance(data, dict) else []
        changes: JsonObject = {}
        now_epoch = int(self.ports.now())
        try:
            sync_persist_interval = max(
                4, int(os.environ.get("XCAGI_RELAY_SYNC_PERSIST_INTERVAL_SEC") or "60")
            )
        except (TypeError, ValueError):
            sync_persist_interval = 60
        # 心跳时间戳不需要每轮 poll 都写盘；降频可显著降低 Windows 上
        # 临时文件替换次数，也减少异常退出时配置被破坏的窗口。
        if now_epoch - int(config.get("last_relay_sync_at") or 0) >= sync_persist_interval:
            changes["last_relay_sync_at"] = now_epoch
        desktop = data.get("desktop") if isinstance(data, dict) else None
        if isinstance(desktop, dict):
            is_paired = (
                str(desktop.get("status") or "") == "paired"
                or int(desktop.get("mobile_user_id") or 0) > 0
            )
            if is_paired:
                changes["paired"] = True
            mobile_username = str(desktop.get("mobile_username") or "").strip()
            if mobile_username:
                changes["mobile_username"] = mobile_username
        updated = self.ports.update_config(binding, changes)
        if updated is None:
            self._discard_poll_connection()
            return
        receipts = self._receipt_rows(updated)
        if receipts is None:
            return
        if free and isinstance(tasks, list):
            for task in tasks:
                if isinstance(task, dict):
                    task_id = str(task.get("task_id") or "")
                    if task_id and task_id not in receipts:
                        self._submit(task, task_id, binding)
        if not (
            isinstance(desktop, dict)
            and desktop.get("status") == "paired"
            and desktop.get("relay_id") == binding.relay_id
        ):
            return
        # Validate the updated snapshot without blocking worker release/admission.
        # The live claim set is still checked under its lock; the row CAS below
        # rejects a receipt replaced since this snapshot was read.
        valid = self._valid_receipts(receipts)
        with self.ports.inflight_lock():
            inflight = self.ports.inflight()
            pending = [
                (key, row)
                for key, row in valid.items()
                if row.get("state") == "pending" and key not in inflight
            ]
        # Limit recovery to one network timeout per heartbeat. Rotate past an
        # unavailable receipt so unrelated tasks can still send their results.
        if pending:
            task_id, receipt = min(pending, key=lambda item: item[1].get("last_attempt", 0))
            retry = {**receipt, "last_attempt": self.ports.now()}
            if self.ports.update_receipt(binding, task_id, receipt, retry):
                self._deliver_receipt(binding, task_id, retry)

    def _release(self, task_id: str, claim: object | None = None) -> None:
        with self.ports.inflight_lock():
            if claim is not None and self._claims.get(task_id) is not claim:
                return
            self._claims.pop(task_id, None)
            self.ports.inflight().discard(task_id)

    def _submit(self, task: JsonObject, task_id: str, binding: RelayBinding) -> None:
        stop = self.ports.stop_signal()
        with self.ports.state_lock():
            if stop.is_set():
                return
            with self.ports.inflight_lock():
                inflight = self.ports.inflight()
                if task_id in inflight or len(inflight) >= self.ports.max_concurrent():
                    return
                claim = self._claims[task_id] = object()
                inflight.add(task_id)
        started = False
        try:
            complete = self.ports.complete_task()

            def run() -> None:
                try:
                    with self.ports.state_lock():
                        admitted = not stop.is_set()
                    if admitted:
                        complete(task, binding.relay_id, binding.desktop_token, binding.base_url)
                finally:
                    self._release(task_id, claim)

            worker = self.ports.create_worker(run, f"relay-task-{task_id[:8]}")
            if stop.is_set():
                return
            worker.start()
            started = True
        finally:
            if not started:
                self._release(task_id, claim)

    def _post_result(
        self,
        task_id: str,
        relay_id: str,
        desktop_token: str,
        base_url: str,
        result: JsonObject,
        started: float,
        *,
        shared: bytes | None,
        ref: str = "",
        binding: JsonObject | None = None,
        owner: int | None = None,
    ) -> None:
        relay_status = str(result.pop("_relay_status", "") or "").strip()
        if not relay_status:
            relay_status = "failed" if result.get("error") else "completed"
        result["elapsed_seconds"] = round(max(0.0, self.ports.monotonic() - started), 1)
        if relay_status in _FAILED_STATUSES or relay_status in _BLOCKED_STATUSES:
            result.setdefault("error_code", relay_status)
            result.setdefault("error_message", str(result.get("error") or "").strip())
        body = e2ee.seal_result(result, shared, ref=ref) if shared else result
        if binding is not None:
            from app.application.super_employee.relay import ORIGIN_KEY

            body = {**body, ORIGIN_KEY: binding}
        if shared is not None and type(owner) is int and owner > 0:
            source = RelayBinding(relay_id, desktop_token, base_url)
            receipt = {
                "owner": owner,
                "created_at": int(self.ports.now()),
                "state": "pending",
                "status": relay_status,
                "result": body,
            }
            if self.ports.update_receipt(source, task_id, None, receipt):
                self._deliver_receipt(source, task_id, receipt)
            return
        self._post_raw_result(task_id, relay_id, desktop_token, base_url, relay_status, body)

    def complete(self, task: JsonObject, relay_id: str, desktop_token: str, base_url: str) -> None:
        task_id = str(task.get("task_id") or "")
        from app.application.super_employee.relay import ORIGIN_KEY, result_binding

        started = self.ports.monotonic()
        binding = result_binding(task)
        error_receipt: JsonObject = {"e2ee_error": True}
        if binding is not None:
            error_receipt[ORIGIN_KEY] = binding
        try:
            config = self.ports.read_config()
            private_key = str(config.get("e2ee_private_key") or "").strip()
            envelope = task.get("payload")
            if not e2ee.is_envelope(envelope) or not private_key:
                if binding is not None:
                    self._safe_post(
                        task_id,
                        relay_id,
                        desktop_token,
                        base_url,
                        error_receipt,
                        started,
                        shared=None,
                        status="failed",
                    )
                    return
                # 兼容尚未生成密钥的旧执行端（服务端对其不强制加密）。
                try:
                    result = self.ports.execute_task(task)
                except BOUNDARY_ERRORS as exc:
                    self.logger.warning(
                        "mobile relay task %s failed: %s", task_id, type(exc).__name__
                    )
                    return
                self._safe_post(
                    task_id, relay_id, desktop_token, base_url, result, started, shared=None
                )
                return
            ref = str(envelope.get("ref") or "") if isinstance(envelope, dict) else ""
            try:
                payload, shared = e2ee.open_envelope(envelope, private_key)
                result = self.ports.execute_task({**task, "payload": payload})
            except BOUNDARY_ERRORS as exc:
                self.logger.warning("mobile relay task %s failed: %s", task_id, type(exc).__name__)
                # 解密或执行失败时只回传错误标记，绝不把明文内容带到云端。
                self._safe_post(
                    task_id,
                    relay_id,
                    desktop_token,
                    base_url,
                    error_receipt,
                    started,
                    shared=None,
                    status="failed",
                )
                return
            self._safe_post(
                task_id,
                relay_id,
                desktop_token,
                base_url,
                result,
                started,
                shared=shared,
                ref=ref,
                binding=binding,
                owner=task.get("created_by_user_id"),
            )
        finally:
            self._release(task_id)

    def _safe_post(
        self,
        task_id: str,
        relay_id: str,
        desktop_token: str,
        base_url: str,
        result: JsonObject,
        started: float,
        *,
        shared: bytes | None,
        ref: str = "",
        status: str = "",
        binding: JsonObject | None = None,
        owner: int | None = None,
    ) -> None:
        try:
            if status:
                self._post_raw_result(task_id, relay_id, desktop_token, base_url, status, result)
                return
            self._post_result(
                task_id,
                relay_id,
                desktop_token,
                base_url,
                result,
                started,
                shared=shared,
                ref=ref,
                binding=binding,
                owner=owner,
            )
        except RECOVERABLE_ERRORS:
            self.logger.warning("mobile relay task %s result report failed", task_id)

    def _receipt_expired(self, receipt: JsonObject) -> bool:
        try:
            hours = max(1, int(os.environ.get("XCAGI_RELAY_RETENTION_HOURS") or "24"))
        except (TypeError, ValueError):
            hours = 24
        return self.ports.now() >= receipt["created_at"] + hours * 3600

    def _deliver_receipt(self, target: RelayBinding, task_id: str, receipt: JsonObject) -> None:
        # The complete endpoint authenticates the device and returns the original
        # SQL row, even when a previous request committed but its response was lost.
        reason = ""
        if self._receipt_expired(receipt):
            reason = "expired"
        elif RelayBinding.from_config(self.ports.read_config(), self.ports.base_url()) != target:
            return
        else:
            try:
                response = self._post_raw_result(
                    task_id,
                    target.relay_id,
                    target.desktop_token,
                    target.base_url,
                    receipt["status"],
                    receipt["result"],
                )
                body = response.json()
                data = body.get("data") if isinstance(body, dict) else None
                saved = data.get("task") if isinstance(data, dict) else None
                if not isinstance(saved, dict):
                    return
                expected = receipt["status"].strip().lower()
                if expected == "done":
                    expected = "completed"
                if expected not in {"completed", "failed", "cancelled", "unknown", "blocked"}:
                    expected = "unknown"
                if (
                    saved.get("task_id") == task_id
                    and saved.get("relay_id") == target.relay_id
                    and saved.get("created_by_user_id") == receipt["owner"]
                    and saved.get("status") == expected
                    and saved.get("result") == receipt["result"]
                ):
                    self.ports.update_receipt(target, task_id, receipt, None)
                    return
                reason = "receipt_mismatch"
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in {400, 401, 403, 404, 409, 410}:
                    return
                reason = (
                    "reconciliation_required"
                    if exc.response.status_code in {400, 409}
                    else "binding_unavailable"
                )
            except RECOVERABLE_ERRORS:
                return
        self._stop_receipt(target, task_id, receipt, reason)

    def _stop_receipt(
        self, target: RelayBinding, task_id: str, receipt: JsonObject, reason: str
    ) -> None:
        self._stop_receipts(target, {task_id: receipt}, reason)

    def _stop_receipts(
        self, target: RelayBinding, receipts: dict[str, JsonObject], reason: str
    ) -> None:
        changes: dict[str, tuple[JsonObject | None, JsonObject | None]] = {}
        for task_id, receipt in receipts.items():
            stopped = {**receipt, "state": reason}
            if reason in {"expired", "binding_unavailable"}:
                stopped.pop("result", None)
            changes[task_id] = (receipt, stopped)
        if changes:
            for task_id in self.ports.update_receipts(target, changes):
                self.logger.warning(
                    "mobile relay task %s result delivery stopped: %s", task_id, reason
                )

    def _post_raw_result(
        self,
        task_id: str,
        relay_id: str,
        desktop_token: str,
        base_url: str,
        status: str,
        result: JsonObject,
    ) -> httpx.Response:
        with self.ports.http_client(self.ports.timeout()) as client:
            return client.post(
                self.ports.api_url(
                    f"/api/mobile/v1/relay/desktop/tasks/{task_id}/complete", base_url
                ),
                json={
                    "relay_id": relay_id,
                    "desktop_token": desktop_token,
                    "status": status,
                    "result": result,
                },
            ).raise_for_status()
