"""Tool/model charges, compensation and run usage summaries.

This component owns no execution or planner state. Its only mutable inputs are
explicit AgentRun/ToolCall records, so accounting can be exercised independently.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

from app.application.agent_orchestrator.run_models import AgentRun, AgentStep, ToolCall
from app.application.agent_orchestrator.runtime_dependencies import RuntimeDependencies
from app.application.agent_orchestrator.task_models import usage_scope_of_run
from app.infrastructure.billing.tenant_budget import TenantBudgetExceeded
from app.utils.operational_errors import RECOVERABLE_ERRORS


class RunUsageLedger:
    def __init__(self, dependencies: RuntimeDependencies) -> None:
        self.dependencies = dependencies

    def record_tool_usage_entry(self, run: AgentRun, tool_call: ToolCall) -> bool:
        if tool_call.cost_units <= 0:
            tool_call.metadata["usage_ledger"] = {"status": "not_required", "cost_units": 0}
            return True
        usage_key = f"{run.run_id}:{tool_call.call_id}:tool_call"
        previous = tool_call.metadata.get("usage_ledger") or {}
        counted = (
            isinstance(previous, dict)
            and previous.get("usage_key") == usage_key
            and (previous.get("status") == "recorded" or previous.get("counted") is True)
        )
        # Metadata is a projection, not permission to execute. The original
        # ledger key is idempotent even if a prior attempt lost its response.
        try:
            from app.infrastructure.billing.model_usage import record_tool_usage

            entry = record_tool_usage(
                run_id=run.run_id,
                user_id=run.user_id,
                tool_id=tool_call.tool_id,
                action=tool_call.action,
                call_id=tool_call.call_id,
                permission=tool_call.permission,
                status="pre_execution",
                cost_units=tool_call.cost_units,
                source="agent_orchestrator.tool_call",
                usage_key=usage_key,
                metadata={
                    "usage_scope": usage_scope_of_run(run),
                    "step_id": tool_call.step_id,
                    "node_id": tool_call.node_id,
                    "attempt_count": tool_call.metadata.get("attempt_count"),
                    "risk": tool_call.metadata.get("risk"),
                    "idempotent": tool_call.metadata.get("idempotent"),
                },
            )
        except TenantBudgetExceeded as exc:
            tool_call.metadata.update(
                billing_status="tenant_budget_exceeded",
                usage_ledger={"status": "denied", "usage_key": usage_key},
            )
            run.status = "failed"
            run.error = str(exc)
            run.metadata["non_retryable"] = True
            run.add_event(
                "billing.tenant_budget_exceeded", run.error, {"call_id": tool_call.call_id}
            )
            return False
        except RECOVERABLE_ERRORS as exc:
            tool_call.metadata["usage_ledger"] = {
                "status": "failed",
                "usage_key": usage_key,
                "counted": counted,
            }
            tool_call.metadata["billing_status"] = "ledger_write_failed"
            run.metadata["tool_usage_ledger_status"] = "failed"
            run.metadata["non_retryable"] = True
            run.status = "failed"
            run.error = "AI tool usage ledger unavailable"
            run.add_event(
                "billing.record_failed",
                "工具调用用量账本写入失败",
                {
                    "call_id": tool_call.call_id,
                    "tool_id": tool_call.tool_id,
                    "action": tool_call.action,
                    "cost_units": tool_call.cost_units,
                    "error": str(exc),
                },
            )
            return False
        tool_call.metadata["usage_ledger"] = {
            "usage_id": entry.get("usage_id"),
            "usage_key": entry.get("usage_key"),
            "entry_type": entry.get("entry_type"),
            "status": "recorded",
        }
        wallet_debit = (
            entry.get("wallet_debit") if isinstance(entry.get("wallet_debit"), dict) else {}
        )
        if wallet_debit:
            tool_call.metadata["wallet_debit"] = wallet_debit
        tool_call.metadata["billing_status"] = entry.get("billing_status")
        tool_call.metadata["billing_source"] = entry.get("billing_source")
        if not counted:
            self.refresh_tool_usage_metadata(run, entry)
        else:
            run.metadata["tool_usage_ledger_status"] = "recorded"
        event_payload = {
            "usage_id": entry.get("usage_id"),
            "call_id": tool_call.call_id,
            "tool_id": tool_call.tool_id,
            "action": tool_call.action,
            "cost_units": entry.get("cost_units"),
            "billing_status": entry.get("billing_status"),
            "billing_source": entry.get("billing_source"),
            "wallet_debit": wallet_debit,
            "source": "agent_orchestrator.tool_call",
        }
        billing_status = str(entry.get("billing_status") or "")
        wallet_payload: dict[str, Any] = (
            dict(wallet_debit) if isinstance(wallet_debit, dict) else {}
        )
        if entry.get("refund"):
            run.status = "failed"
            run.error = "AI tool usage has a refund receipt"
            run.metadata["non_retryable"] = True
            run.add_event("billing.refund_exists", run.error, event_payload)
            return False
        if billing_status == "debited":
            self.refresh_wallet_balance_metadata(run, wallet_payload)
            run.add_event("billing.debited", "工具调用用量已从 AI 钱包扣减", event_payload)
            return True
        if billing_status == "insufficient_balance":
            self.refresh_wallet_balance_metadata(run, wallet_payload)
            run.status = "failed"
            run.error = "AI tool wallet balance insufficient"
            run.add_event("billing.insufficient_balance", run.error, event_payload)
            return False
        if billing_status == "market_debit_failed":
            run.status = "failed"
            run.error = "AI tool market wallet debit failed"
            run.add_event("billing.debit_failed", run.error, event_payload)
            return False
        if billing_status == "market_debit_pending":
            run.status = "failed"
            run.error = "AI tool market wallet debit pending reconciliation"
            run.metadata["non_retryable"] = True
            run.add_event("billing.debit_failed", run.error, event_payload)
            return False
        if billing_status == "metered" and wallet_debit.get("status") == "audit_only":
            run.add_event("billing.recorded", "工具调用用量已写入 AI 账本", event_payload)
            return True
        # A pending or unrecognized debit cannot authorize another invocation.
        # Keep the original usage key for reconciliation; never retry as a new call.
        run.status = "failed"
        run.error = "AI tool wallet debit unconfirmed"
        run.metadata["non_retryable"] = True
        run.add_event("billing.debit_unconfirmed", run.error, event_payload)
        return False

    @classmethod
    def record_tool_usage_refund(cls, run: AgentRun, tool_call: ToolCall, *, reason: str) -> None:
        usage_ledger = (
            tool_call.metadata.get("usage_ledger")
            if isinstance(tool_call.metadata.get("usage_ledger"), dict)
            else {}
        )
        if not isinstance(usage_ledger, dict):
            usage_ledger = {}
        usage_key = str(usage_ledger.get("usage_key") or "")
        previous = tool_call.metadata.get("wallet_refund")
        previous = previous if isinstance(previous, dict) else {}
        previous_status = str(previous.get("status") or "")
        if not usage_key or previous_status in {
            "refunded", "not_charged", "audit_only", "not_required",
        }:
            return
        try:
            from app.infrastructure.billing.model_usage import refund_tool_usage

            entry = refund_tool_usage(
                usage_key=usage_key, refund_key=f"{usage_key}:refund", reason=reason
            )
        except RECOVERABLE_ERRORS as exc:
            if previous_status in {"failed", "refund_pending", "debit_pending"}:
                return
            tool_call.metadata["wallet_refund"] = {"status": "failed", "message": str(exc)}
            run.metadata["tool_usage_refund_status"] = "failed"
            run.add_event(
                "billing.refund_failed",
                "工具调用失败补偿记录失败",
                {
                    "call_id": tool_call.call_id,
                    "tool_id": tool_call.tool_id,
                    "action": tool_call.action,
                    "usage_key": usage_key,
                    "error": str(exc),
                },
            )
            return
        refund = entry.get("refund") if isinstance(entry.get("refund"), dict) else {}
        if not refund:
            refund = {"status": str(entry.get("refund_status") or "failed")}
        if refund == previous:
            return
        tool_call.metadata["wallet_refund"] = refund
        cls.refresh_tool_refund_metadata(
            run, refund, count=previous_status not in {"refund_pending", "refunded"}
        )
        cls.refresh_wallet_balance_metadata(run, refund)
        status = str(refund.get("status") or "")
        event_type = (
            "billing.refunded"
            if status == "refunded"
            else "billing.refund_pending"
            if status in {"refund_pending", "debit_pending"}
            else "billing.refund_failed"
            if status in {"failed", "usage_not_found"}
            else "billing.refund_recorded"
        )
        run.add_event(
            event_type,
            "工具调用失败已记录补偿",
            {
                "call_id": tool_call.call_id,
                "tool_id": tool_call.tool_id,
                "action": tool_call.action,
                "usage_key": usage_key,
                "refund_status": status,
                "cost_units": refund.get("cost_units"),
                "wallet_refund": refund,
            },
        )

    @staticmethod
    def refresh_wallet_balance_metadata(run: AgentRun, wallet_debit: dict[str, Any]) -> None:
        if "balance_after_units" in wallet_debit:
            run.metadata["model_wallet_balance_units"] = wallet_debit.get("balance_after_units", 0)
            run.metadata["ai_wallet_balance_units"] = wallet_debit.get("balance_after_units", 0)
        if "balance_after_yuan" in wallet_debit:
            run.metadata["model_wallet_balance_yuan"] = wallet_debit.get("balance_after_yuan")
            run.metadata["ai_wallet_balance_yuan"] = wallet_debit.get("balance_after_yuan")

    @staticmethod
    def refresh_tool_usage_metadata(run: AgentRun, entry: dict[str, Any]) -> None:
        run.metadata["tool_usage_entry_count"] = (
            int(run.metadata.get("tool_usage_entry_count") or 0) + 1
        )
        run.metadata["tool_usage_cost_units_total"] = int(
            run.metadata.get("tool_usage_cost_units_total") or 0
        ) + int(entry.get("cost_units") or 0)
        run.metadata["tool_usage_ledger_status"] = "recorded"

    @staticmethod
    def refresh_tool_refund_metadata(
        run: AgentRun, refund: dict[str, Any], *, count: bool = True
    ) -> None:
        if count and refund.get("status") not in {"failed", "debit_pending", "usage_not_found"}:
            run.metadata["tool_usage_refund_count"] = (
                int(run.metadata.get("tool_usage_refund_count") or 0) + 1
            )
        if str(refund.get("status") or "") == "refunded":
            run.metadata["tool_usage_refund_cost_units_total"] = int(
                run.metadata.get("tool_usage_refund_cost_units_total") or 0
            ) + int(refund.get("cost_units") or 0)
        run.metadata["tool_usage_refund_status"] = str(refund.get("status") or "")

    @staticmethod
    def cost_units_total(run: AgentRun) -> int:
        return sum(int(call.cost_units or 0) for call in run.tool_calls)

    def step_cost_units(self, step: AgentStep) -> int:
        spec = self.dependencies.action_spec(step.tool_id, step.action)
        try:
            return int(getattr(spec, "cost_units", 0) or 0)
        except (TypeError, ValueError):
            return 0

    def refresh_run_cost_metadata(self, run: AgentRun) -> None:
        run.metadata["tool_call_count"] = len(run.tool_calls)
        run.metadata["cost_units_total"] = self.cost_units_total(run)
        run.metadata["ai_cost_units_total"] = int(run.metadata["cost_units_total"]) + int(
            run.metadata.get("llm_cost_units_total") or 0
        )
        self.dependencies.refresh_budget(run)

    @staticmethod
    def refresh_model_usage_metadata(run: AgentRun, entry: dict[str, Any]) -> None:
        run.metadata["model_usage_entry_count"] = (
            int(run.metadata.get("model_usage_entry_count") or 0) + 1
        )
        run.metadata["model_usage_cost_units_total"] = int(
            run.metadata.get("model_usage_cost_units_total") or 0
        ) + int(entry.get("cost_units") or 0)
        run.metadata["model_usage_ledger_status"] = "recorded"

    def refresh_llm_metadata(self, run: AgentRun) -> None:
        from app.application.agent_orchestrator.run_model_support import refresh_llm_totals

        refresh_llm_totals(run)
        self.refresh_run_cost_metadata(run)

    @staticmethod
    def append_llm_summary_to_final_output(run: AgentRun) -> None:
        final_output = dict(run.final_output or {})
        if run.llm_calls:
            final_output["llm_calls"] = [call.to_dict() for call in run.llm_calls]
            final_output["llm_token_total"] = run.metadata.get("llm_token_total", 0)
            final_output["llm_cost_units_total"] = run.metadata.get("llm_cost_units_total", 0)
        if "tool_usage_entry_count" in run.metadata:
            final_output["tool_usage_entry_count"] = run.metadata.get("tool_usage_entry_count", 0)
            final_output["tool_usage_cost_units_total"] = run.metadata.get(
                "tool_usage_cost_units_total", 0
            )
            final_output["tool_usage_ledger_status"] = run.metadata.get(
                "tool_usage_ledger_status", ""
            )
        if "tool_usage_refund_status" in run.metadata or "tool_usage_refund_count" in run.metadata:
            final_output["tool_usage_refund_count"] = run.metadata.get("tool_usage_refund_count", 0)
            final_output["tool_usage_refund_cost_units_total"] = run.metadata.get(
                "tool_usage_refund_cost_units_total", 0
            )
            final_output["tool_usage_refund_status"] = run.metadata.get(
                "tool_usage_refund_status", ""
            )
        final_output["ai_cost_units_total"] = run.metadata.get("ai_cost_units_total", 0)
        run.final_output = final_output

    @staticmethod
    def refresh_repair_metadata(run: AgentRun) -> None:
        run.metadata["observation_count"] = sum(len(step.observations) for step in run.steps)
        run.metadata["repair_count"] = sum(len(step.repair_history) for step in run.steps)


def reconcile_pending_tool_refunds(
    *,
    repository: Any,
    cursor: dict[str, str],
    stopped: Callable[[], bool],
    limit: int = 30,
) -> int:
    """Retry only an existing refund intent, using its original idempotency key."""
    from app.application.agent_orchestrator.run_sql_repository import SQLAlchemyAgentRunRepository
    from app.db.models.agent import AgentRunRecord
    from app.domain.task_lifecycle.results import execution_result_requires_reconciliation

    if not isinstance(repository, SQLAlchemyAgentRunRepository) or stopped():
        return 0
    states = ("failed", "completed", "blocked", "cancelled", "unknown")
    with repository.transaction(read_only=True) as db:
        rows = (
            db.query(AgentRunRecord.run_id)
            .filter(
                AgentRunRecord.status.in_(states),
                AgentRunRecord.run_id > cursor.get("after", ""),
                AgentRunRecord.payload_json.contains('"wallet_refund"'),
            )
            .order_by(AgentRunRecord.run_id)
            .limit(max(1, min(int(limit), 100)))
            .all()
        )
    changed = 0
    for (run_id,) in rows:
        if stopped():
            return changed
        cursor["after"] = run_id
        run = repository.get(run_id)
        if run is None or run.status not in states:
            continue
        previous = copy.deepcopy(run)
        for call in run.tool_calls:
            if stopped():
                break
            refund = call.metadata.get("wallet_refund")
            usage = call.metadata.get("usage_ledger") or {}
            if (
                not isinstance(refund, dict)
                or refund.get("status") not in {
                    "failed",
                    "refund_pending",
                    "debit_pending",
                    "usage_not_found",
                }
                or not isinstance(usage, dict)
                or usage.get("usage_key") != f"{run.run_id}:{call.call_id}:tool_call"
                or call.status != "failed"
                or call.output.get("success") is not False
                or call.output.get("error_code") == "tool_billing_blocked"
                or execution_result_requires_reconciliation(call.output)
            ):
                continue
            RunUsageLedger.record_tool_usage_refund(run, call, reason=call.error)
        if run.to_dict() != previous.to_dict():
            RunUsageLedger.append_llm_summary_to_final_output(run)
            if repository.save_if_unchanged(run, previous):
                changed += 1
    if len(rows) < max(1, min(int(limit), 100)):
        cursor.pop("after", None)
    return changed
