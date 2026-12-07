# mypy: disable-error-code="arg-type"
"""Employee runtime service port.

When the Employee domain is extracted to its own process, the only thing the
rest of the codebase has to swap is the implementation registered via
``set_default_employee_client``. The default in-process implementation lazily
imports ``employee_executor`` so this module stays cheap to import even from
non-Employee callers.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from threading import Lock
from typing import Any, Dict, Iterable, List, Optional, Tuple, cast


def handoff_digest(value: Any) -> str:
    import hashlib
    import json

    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class ManagementDispatchRequired(PermissionError):
    """The standalone store has no management-host actor session."""

    def __init__(self, employee_id: str, owner_id: str, *, retired: bool) -> None:
        reason = (
            f"原岗位已退役，请通过管理端小X调用 {owner_id} 的技能 {employee_id}"
            if retired
            else f"请通过管理端小X向 {owner_id} 派工"
        )
        super().__init__(reason)
        self.status_code = 410 if retired else 409
        self.detail = {
            "code": "management_dispatch_required",
            "message": reason,
            "management_endpoint": "/api/agent/tasks",
            "employee_id": owner_id,
        }
        if retired:
            self.detail["management_skill_id"] = employee_id


def is_migrated_store_product(employee_id: str) -> bool:
    from modstore_server.duty_roster import (
        is_retired_duty_employee_id,
        normalize_employee_pack_id,
    )

    pid = normalize_employee_pack_id(employee_id).replace("_", "-")
    return pid.startswith("store-") and is_retired_duty_employee_id(
        pid.removeprefix("store-")
    )


def require_store_execution_id(employee_id: str) -> None:
    from modstore_server.duty_roster import (
        MANAGEMENT_SKILL_OWNERS,
        is_planned_duty_employee_id,
        normalize_employee_pack_id,
    )

    pid = normalize_employee_pack_id(employee_id).replace("_", "-")
    if pid in MANAGEMENT_SKILL_OWNERS:
        raise ManagementDispatchRequired(
            pid, MANAGEMENT_SKILL_OWNERS[pid], retired=True
        )
    if is_planned_duty_employee_id(pid):
        raise ManagementDispatchRequired(pid, pid, retired=False)


def accessible_employee_pack_ids(
    session: Any, user_id: int, pack_ids: Iterable[str], *, execute: bool = False
) -> set[str]:
    """Resolve account visibility through the employee-domain service boundary."""
    from modstore_server.employee_runtime import accessible_employee_pack_ids as resolve_ids

    return resolve_ids(session, user_id, pack_ids, execute=execute)


def encrypt_employee_policy(payload: str) -> str:
    """Encrypt an employee-domain policy through the service boundary."""

    from modstore_server.llm_crypto import encrypt_secret

    return encrypt_secret(payload)


def decrypt_employee_policy(ciphertext: str) -> str:
    """Decrypt an employee-domain policy through the service boundary."""

    from modstore_server.llm_crypto import decrypt_secret

    return decrypt_secret(ciphertext)


class EmployeeRuntimeClient(ABC):
    """Public surface other domains may rely on."""

    @abstractmethod
    def list_employees(self) -> List[Dict[str, Any]]: ...

    @abstractmethod
    def get_employee_status(self, employee_id: str) -> Dict[str, Any]: ...

    @abstractmethod
    def execute_task(
        self,
        *,
        employee_id: str,
        task: str,
        input_data: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        bench_llm_override: Optional[Tuple[str, str]] = None,
    ) -> Dict[str, Any]: ...


class InProcessEmployeeRuntimeClient(EmployeeRuntimeClient):
    """Wraps the legacy ``employee_executor`` calls so existing behavior is
    preserved while we migrate callers off direct imports."""

    def list_employees(self) -> List[Dict[str, Any]]:
        from modstore_server.employee_executor import list_employees as _list_employees

        return list(_list_employees())

    def get_employee_status(self, employee_id: str) -> Dict[str, Any]:
        from modstore_server.employee_executor import get_employee_status as _status

        return cast(Dict[str, Any], _status(employee_id))

    def execute_task(
        self,
        *,
        employee_id: str,
        task: str,
        input_data: Optional[Dict[str, Any]] = None,
        user_id: Optional[int] = None,
        bench_llm_override: Optional[Tuple[str, str]] = None,
    ) -> Dict[str, Any]:
        from modstore_server.employee_executor import execute_employee_task

        return cast(
            Dict[str, Any],
            execute_employee_task(
                employee_id,
                task,
                input_data or {},
                user_id,
                bench_llm_override=bench_llm_override,
            ),
        )


_LOCK = Lock()
_default: EmployeeRuntimeClient | None = None


def get_default_employee_client() -> EmployeeRuntimeClient:
    global _default
    with _LOCK:
        if _default is None:
            _default = InProcessEmployeeRuntimeClient()
        return _default


def set_default_employee_client(client: Optional[EmployeeRuntimeClient]) -> None:
    global _default
    with _LOCK:
        _default = client


__all__ = [
    "EmployeeRuntimeClient",
    "InProcessEmployeeRuntimeClient",
    "decrypt_employee_policy",
    "encrypt_employee_policy",
    "get_default_employee_client",
    "set_default_employee_client",
]
