"""员工触发绑定值对象。

把 manifest 顶层 ``triggers``（on_error / on_quality_fail / on_coverage_miss）
+ ``sla``（escalate_to_human / timeout）建模为「该员工应订阅的事件类型 + 预算约束」。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.domain.employee.events import event_types_for_triggers


@dataclass(frozen=True)
class TriggerBinding:
    employee_id: str
    event_types: tuple[str, ...] = field(default_factory=tuple)
    max_patch_budget_tokens: int = 0
    max_patch_steps: int = 0
    escalate_to_human: bool = False
    required_autonomy_level: int | None = None

    @property
    def active(self) -> bool:
        return bool(self.event_types)

    def repair_limits(self) -> dict[str, Any]:
        return {
            "max_patch_budget_tokens": self.max_patch_budget_tokens,
            "max_patch_steps": self.max_patch_steps,
            "escalate_to_human": self.escalate_to_human,
        }

    @classmethod
    def from_manifest(cls, employee_id: str, manifest: dict[str, Any] | None) -> TriggerBinding:
        manifest = manifest if isinstance(manifest, dict) else {}
        triggers = manifest.get("triggers") if isinstance(manifest.get("triggers"), dict) else {}
        v2 = (
            manifest.get("employee_config_v2")
            if isinstance(manifest.get("employee_config_v2"), dict)
            else {}
        )
        if not isinstance(v2, dict):
            v2 = {}
        if not triggers and isinstance(v2.get("triggers"), dict):
            triggers = v2["triggers"]
        sla = manifest.get("sla") if isinstance(manifest.get("sla"), dict) else {}
        if not sla and isinstance(v2.get("sla"), dict):
            sla = v2["sla"]
        level = triggers.get("required_autonomy_level")
        if "required_autonomy_level" in triggers and (
            type(level) is not int or not 4 <= level <= 6
        ):
            # Malformed explicit policy must not downgrade to an ordinary trigger.
            return cls(employee_id=str(employee_id or "").strip())
        limits = {
            key: triggers.get(key, 0)
            for key in ("max_patch_budget_tokens", "max_patch_steps")
        }
        escalation = sla.get("escalate_to_human", False)
        if (
            any(type(value) is not int or value < 0 for value in limits.values())
            or type(escalation) is not bool
        ):
            return cls(employee_id=str(employee_id or "").strip())
        event_types = tuple(event_types_for_triggers(triggers))
        if not isinstance(sla, dict):
            sla = {}
        if not isinstance(triggers, dict):
            triggers = {}
        return cls(
            employee_id=str(employee_id or "").strip(),
            event_types=event_types,
            max_patch_budget_tokens=limits["max_patch_budget_tokens"],
            max_patch_steps=limits["max_patch_steps"],
            escalate_to_human=escalation,
            required_autonomy_level=level,
        )


EVENT_BINDING_KEY = "_employee_event_binding"


def event_repair_limits(context: dict[str, Any]) -> tuple[int, int, bool]:
    """Read only the host-frozen subscription policy, never event request parameters."""
    marker = context.get(EVENT_BINDING_KEY)
    if marker is None:
        return 0, 0, False
    if not isinstance(marker, dict):
        raise ValueError("employee_event_budget_invalid")
    tokens = marker.get("max_patch_budget_tokens", 0)
    steps = marker.get("max_patch_steps", 0)
    escalate = marker.get("escalate_to_human", False)
    if (
        type(tokens) is not int
        or tokens < 0
        or type(steps) is not int
        or steps < 0
        or type(escalate) is not bool
    ):
        raise ValueError("employee_event_budget_invalid")
    return tokens, steps, escalate


def event_model_budget_remaining(limit: int, requests: dict[str, Any]) -> int:
    """Reuse durable model receipts; unresolved or missing accounting never restores credit."""
    remaining = limit
    for request in requests.values():
        if not isinstance(request, dict):
            raise ValueError("employee_event_budget_unverified")
        reserved = request.get("patch_token_reservation")
        usage = request.get("usage")
        if type(reserved) is not int or reserved <= 0:
            raise ValueError("employee_event_budget_unverified")
        if isinstance(usage, dict) and request.get("state") in {"completed", "failed"}:
            used = usage.get("total_tokens")
            if type(used) is not int or used < 0:
                raise ValueError("employee_event_budget_unverified")
        else:
            used = reserved
        remaining -= used
    return max(0, remaining)


__all__ = [
    "EVENT_BINDING_KEY",
    "TriggerBinding",
    "event_model_budget_remaining",
    "event_repair_limits",
]
