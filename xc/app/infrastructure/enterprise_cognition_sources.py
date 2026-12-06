"""SELECT-only infrastructure adapters over existing SQLAlchemy authorities and RBAC."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, TypeVar

from sqlalchemy import false, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models.accounting import JournalEntry
from app.db.models.agent import AgentRunRecord, AgentTaskRecord
from app.db.models.ai_employee import AiEmployeeProfile
from app.db.models.customer import Customer
from app.db.models.employee_run_log import EmployeeRunLog
from app.db.models.finance import FinancialTransaction
from app.db.models.inventory import InventoryTransaction
from app.db.models.mrp import ManufacturingOrder
from app.db.models.purchase import PurchaseInbound, PurchaseOrder, Supplier
from app.db.models.sales import SalesOrder
from app.db.models.user import User
from app.domain.employee.capability import parse_capabilities
from app.domain.enterprise_cognition.catalog import EntityDefinition
from app.domain.task_lifecycle.adapters import LegacyTransitionError, canonicalize
from app.domain.task_lifecycle.machine import TERMINAL
from app.infrastructure.auth.enterprise_scope import SourceScope

_T = TypeVar("_T")

_MODELS: dict[str, Any] = {
    "order": SalesOrder,
    "customer": Customer,
    "employee": AiEmployeeProfile,
    "task": AgentTaskRecord,
    "fund": FinancialTransaction,
    "journal_entry": JournalEntry,
    "inventory": InventoryTransaction,
    "production": ManufacturingOrder,
    "supplier": Supplier,
    "purchase_order": PurchaseOrder,
    "purchase_inbound": PurchaseInbound,
}
_FIELDS = {
    "order": (
        "id",
        "order_no",
        "customer_id",
        "state",
        "status",
        "invoice_status",
        "payment_state",
        "total_amount",
        "paid_amount",
        "currency",
        "remark",
        "backorder_of_id",
        "return_of_id",
    ),
    "customer": (
        "id",
        "customer_name",
        "credit_limit",
        "credit_used",
        "is_credit_limited",
    ),
    "employee": ("employee_id", "display_name", "mod_id", "user_id", "owner_user_id"),
    "task": (
        "task_id",
        "title",
        "status",
        "attention_state",
        "active_run_id",
        "root_run_id",
        "attempt",
        "run_count",
    ),
    "inventory": (
        "id",
        "ledger_id",
        "product_id",
        "warehouse_id",
        "location_id",
        "transaction_type",
        "quantity",
        "before_quantity",
        "after_quantity",
        "transaction_date",
        "sales_order_id",
        "sales_order_item_id",
    ),
    "production": (
        "id",
        "order_no",
        "bom_id",
        "product_id",
        "product_name",
        "quantity",
        "warehouse_id",
        "status",
    ),
    "supplier": ("id", "code", "name", "status", "rating", "payment_terms"),
    "purchase_order": (
        "id",
        "order_no",
        "supplier_id",
        "warehouse_id",
        "order_date",
        "delivery_date",
        "total_amount",
        "paid_amount",
        "status",
    ),
    "purchase_inbound": (
        "id",
        "inbound_no",
        "order_id",
        "supplier_id",
        "warehouse_id",
        "inbound_date",
        "total_amount",
        "status",
    ),
    "journal_entry": (
        "id",
        "entry_no",
        "journal_date",
        "status",
        "reference_type",
        "reference_id",
        "debit_total",
        "credit_total",
        "reversed_of_id",
        "reversed_at",
        "credit_note_of_id",
        "is_credit_note",
    ),
    "fund": (
        "id",
        "transaction_type",
        "amount",
        "currency",
        "reference_type",
        "reference_id",
        "journal_entry_id",
        "status",
        "due_date",
        "transaction_date",
        "counterparty_id",
    ),
}


def json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.replace(tzinfo=value.tzinfo or UTC).astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _bounded_details(state: dict[str, Any], key: str, rows, fields: tuple[str, ...]) -> None:
    """Keep the existing 200-row read view and bind its entire scoped source.

    An edit outside the visible page must change the entity version too.
    Hash only the authorized, allowlisted detail fields, in original ID order.
    The omitted rows themselves are never returned to the model.
    """
    limit = 200
    state[key] = [
        {field: json_value(getattr(row, field)) for field in fields} for row in rows[:limit]
    ]
    state[f"{key}_truncated"] = len(rows) > limit
    if len(rows) > limit:
        # Incremental digest avoids retaining an unbounded second projection.
        digest = hashlib.sha256()
        for row in rows:
            encoded = json.dumps(
                {field: json_value(getattr(row, field)) for field in fields},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
        state[f"{key}_total_count"] = len(rows)
        state[f"{key}_full_sha256"] = digest.hexdigest()


def _matches_source_id(column, entity_id: str | int):
    """Bind a public reference in the mapped authority column's native type."""
    if column.type.python_type is int:
        if isinstance(entity_id, str):
            if not (0 < len(entity_id) <= 160 and entity_id.isascii() and entity_id.isdigit()):
                return false()
            entity_id = int(entity_id)
        # SQLite's INTEGER binding accepts at most a signed 64-bit value.
        if type(entity_id) is not int or not 0 < entity_id < 2**63:
            return false()
    elif type(entity_id) is int:
        entity_id = str(entity_id)
    elif not isinstance(entity_id, str) or "\0" in entity_id:
        return false()
    return column == entity_id


class AuthorityReader:
    def __init__(
        self, host_session_factory=None, permission_loader=None, business_session_factory=None
    ):
        if host_session_factory is None:
            from app.db import HostSessionLocal

            host_session_factory = HostSessionLocal
        self.host_session_factory = host_session_factory
        if business_session_factory is None:
            from app.db import SessionLocal

            business_session_factory = SessionLocal
        self.business_session_factory = business_session_factory
        self.permission_loader = permission_loader

    def authorize(self, scope: SourceScope, definition: EntityDefinition) -> None:
        scope.validate()
        with self.host_session_factory() as db:
            actor = db.scalar(
                select(User).where(
                    User.id == int(scope.actor_id),
                    User.tenant_id == scope.tenant_id,
                    User.is_active.is_(True),
                )
            )
            if actor is None:
                raise PermissionError("enterprise_identity_required")
            if definition.permission:
                if self.permission_loader is None:
                    from app.domain.shared_services.auth_service import get_auth_service

                    permissions = get_auth_service().get_user_permissions(actor)
                else:
                    permissions = self.permission_loader(actor)
                if definition.permission not in permissions:
                    raise PermissionError("enterprise_permission_denied")

    def _statement(self, definition: EntityDefinition, scope: SourceScope):
        model = _MODELS[definition.entity_type]
        statement = select(model)
        if definition.entity_type == "employee":
            statement = statement.join(User, User.id == model.owner_user_id).where(
                User.tenant_id == scope.tenant_id,
                model.owner_user_id == int(scope.actor_id),
            )
            if scope.mod_id:
                statement = statement.where(model.mod_id == scope.mod_id)
        else:
            tenant = str(scope.tenant_id) if definition.entity_type == "task" else scope.tenant_id
            statement = statement.where(model.tenant_id == tenant)
            if definition.entity_type == "task":
                statement = statement.where(model.user_id == scope.actor_id)
        return statement

    def _in_source(
        self, db: Session, definition: EntityDefinition, operation: Callable[[Session], _T]
    ) -> _T:
        factory = (
            self.host_session_factory
            if definition.entity_type in {"employee", "task"}
            else self.business_session_factory
        )
        # Source transactions are SELECT-only and separate from the host's
        # derived-view write transaction, even when both resolve to one database.
        with factory() as source:
            return operation(source)

    @staticmethod
    def _task_visible(source, row, scope) -> bool:
        if row is None:
            return False
        if not row.active_run_id:
            return not bool(scope.mod_id)
        run = source.get(AgentRunRecord, row.active_run_id)
        if run is None or run.user_id != scope.actor_id:
            return False
        try:
            payload = json.loads(run.payload_json)
            runtime = payload["metadata"]["runtime_context"]
            binding = runtime.get("_mod_authorization") or {}
            mod_id = binding.get("mod_id") or ""
            return bool(
                str(runtime.get("tenant_id") or "") == str(scope.tenant_id)
                and mod_id == scope.mod_id
                and (not runtime.get("mod_id") or runtime["mod_id"] == mod_id)
            )
        except (ValueError, KeyError, TypeError, AttributeError):
            return False

    def visible(
        self, db, definition: EntityDefinition, scope: SourceScope, entity_id: str | int
    ) -> bool:
        model = _MODELS[definition.entity_type]
        column = getattr(model, definition.id_field)
        match = _matches_source_id(column, entity_id)
        if definition.entity_type == "task":
            return self._in_source(
                db,
                definition,
                lambda source: self._task_visible(
                    source,
                    source.scalar(self._statement(definition, scope).where(match)),
                    scope,
                ),
            )
        statement = self._statement(definition, scope).with_only_columns(column).where(match)
        return self._in_source(db, definition, lambda source: source.scalar(statement) is not None)

    def list_refs(self, db, definition: EntityDefinition, scope: SourceScope, limit: int) -> dict:
        model = _MODELS[definition.entity_type]
        column = getattr(model, definition.id_field)
        changed_column = (
            model.transaction_date if definition.entity_type == "inventory" else model.updated_at
        )
        statement = (
            self._statement(definition, scope)
            .with_only_columns(column)
            .order_by(changed_column.desc(), column)
            .limit(limit + 1)
        )
        scanned_more = False
        if definition.entity_type == "task":

            def visible_tasks(source):
                rows = list(
                    source.scalars(
                        self._statement(definition, scope)
                        .order_by(model.updated_at.desc(), column)
                        .limit(201)
                    )
                )
                return (
                    [row.task_id for row in rows[:200] if self._task_visible(source, row, scope)],
                    len(rows) > 200,
                )

            ids, scanned_more = self._in_source(db, definition, visible_tasks)
        else:
            ids = self._in_source(db, definition, lambda source: list(source.scalars(statement)))
        return {
            "refs": [
                {"entity_type": definition.entity_type, "entity_id": str(item)}
                for item in ids[:limit]
            ],
            "has_more": scanned_more or len(ids) > limit,
            "source": definition.source,
            "scope": "current_actor_visible_recent",
            "limit": limit,
        }

    def read(
        self, db, definition: EntityDefinition, scope: SourceScope, entity_id: str | int
    ) -> dict | None:
        model = _MODELS[definition.entity_type]
        statement = (
            self._statement(definition, scope)
            .where(_matches_source_id(getattr(model, definition.id_field), entity_id))
            .execution_options(populate_existing=True)
        )

        def load(source: Session) -> dict | None:
            row = source.scalar(statement)
            if row is None or (
                definition.entity_type == "task" and not self._task_visible(source, row, scope)
            ):
                return None
            state = {
                field: json_value(getattr(row, field)) for field in _FIELDS[definition.entity_type]
            }
            if definition.entity_type == "order":
                self._order_quantities(row, scope, state)
            elif definition.entity_type == "employee":
                self._employee_observation(source, row, scope, state)
            elif definition.entity_type == "journal_entry":
                fields: tuple[str, ...] = (
                    "id",
                    "account_id",
                    "account_code",
                    "debit",
                    "credit",
                    "partner_id",
                )
                lines = sorted(
                    (line for line in row.lines if line.tenant_id == scope.tenant_id),
                    key=lambda line: line.id,
                )
                _bounded_details(state, "lines", lines, fields)
                # Raw journal lines are evidence, not a cash or receivables balance.
            elif definition.entity_type in {"purchase_order", "purchase_inbound"}:
                fields = (
                    ("id", "product_id", "quantity", "received_quantity", "unit", "status")
                    if definition.entity_type == "purchase_order"
                    else ("id", "product_id", "quantity", "unit", "amount")
                )
                items = sorted(
                    (item for item in row.items if item.tenant_id == scope.tenant_id),
                    key=lambda item: item.id,
                )
                _bounded_details(state, "items", items, fields)
                # Read document lines, never manufacture accounts payable or stock balances.
            elif definition.entity_type == "production":
                fields = ("id", "product_id", "quantity", "consumed_quantity", "unit")
                state["lines"] = [
                    {key: json_value(getattr(line, key)) for key in fields}
                    for line in sorted(row.lines, key=lambda item: item.id)
                    if line.tenant_id == scope.tenant_id
                ]
            # Movement time is not a revision timestamp; never substitute it.
            changed_at = None if definition.entity_type == "inventory" else row.updated_at
            return {"state": state, "source_last_changed": json_value(changed_at)}

        return self._in_source(db, definition, load)

    def _employee_observation(self, source, row, scope, state):
        """Bind observations to the existing profile, never infer execution grants."""
        identity = source.scalar(
            select(User).where(User.id == row.user_id, User.tenant_id == scope.tenant_id)
        )
        # A reused or incorrectly linked AI user cannot prove another employee's
        # identity, even when the tenant and generic ai_employee role match.
        canonical_identity = (
            identity is not None
            and identity.role == "ai_employee"
            and identity.username == f"ai-employee:{row.employee_id}"
        )
        state["role"] = "ai_employee" if canonical_identity else None
        state["identity_active"] = bool(identity.is_active) if canonical_identity else None
        state["capability_evidence"] = {
            "status": "unknown",
            "source": "installed_employee_pack",
            "declared": [],
            "independent_verified": False,
        }
        state["workload"] = {
            "status": "unknown",
            "source": "employee_run_logs",
            "scope": "current_actor_employee_active_store",
            "capacity_verified": False,
        }
        state["performance"] = {
            "status": "unknown",
            "source": "employee_run_logs",
            "scope": "current_actor_employee_active_store",
            "independent_business_verified": False,
            "cost_attribution": "unknown",
        }
        # A host view of another Mod's employee cannot attribute its local ledger
        # or registry observations to that Mod.
        if (row.mod_id or "") != scope.mod_id:
            return
        from app.infrastructure.mods.employee_registry import get_employee_registry

        try:
            packs = [
                pack
                for pack in get_employee_registry().list_packs()
                if pack.get("pack_id") == row.employee_id
            ]
            if len(packs) == 1:
                declared = parse_capabilities({"employee": packs[0].get("employee")})
                state["capability_evidence"].update(
                    status="declared",
                    pack_version=str(packs[0].get("version") or ""),
                    declared=[item.key for item in declared],
                )
        except (OSError, ValueError, TypeError):
            # Registry unavailable is not evidence of missing capabilities.
            pass

        try:
            with self.business_session_factory() as business:
                grouped = business.execute(
                    select(
                        EmployeeRunLog.status,
                        EmployeeRunLog.verified,
                        EmployeeRunLog.finished_at.is_not(None),
                        func.count(EmployeeRunLog.id),
                    )
                    .where(
                        EmployeeRunLog.employee_id == row.employee_id,
                        EmployeeRunLog.tenant_id == scope.tenant_id,
                        EmployeeRunLog.user_id == int(scope.actor_id),
                    )
                    .group_by(
                        EmployeeRunLog.status,
                        EmployeeRunLog.verified,
                        EmployeeRunLog.finished_at.is_not(None),
                    )
                ).all()
        except SQLAlchemyError:
            return
        counts: dict[str, int] = {}
        finished_counts: dict[str, int] = {}
        legacy_marked_successes = incomplete_terminal = 0
        for status, verified, finished, count in grouped:
            try:
                canonical = canonicalize("employee", status)
            except LegacyTransitionError:
                canonical = "unknown"
            counts[canonical] = counts.get(canonical, 0) + int(count)
            if canonical in TERMINAL:
                if not finished:
                    incomplete_terminal += int(count)
                    continue
                finished_counts[canonical] = finished_counts.get(canonical, 0) + int(count)
                if canonical == "succeeded" and verified == 1:
                    legacy_marked_successes += int(count)
        # Current ledger writes verified=0; a legacy flag is historical metadata,
        # not proof of an execution contract or independent business acceptance.
        state["performance"].update(
            status="observed" if counts else "no_history",
            recorded_runs=sum(counts.values()),
            finished_terminal_counts=finished_counts,
            legacy_marked_success_count=legacy_marked_successes,
            unmarked_success_count=finished_counts.get("succeeded", 0) - legacy_marked_successes,
            incomplete_terminal_count=incomplete_terminal,
        )
        state["workload"].update(
            status="observed" if counts else "no_history",
            counts=counts,
            open_count=sum(count for key, count in counts.items() if key not in TERMINAL),
            running_count=counts.get("running", 0),
            unresolved_count=counts.get("unknown", 0),
        )

    @staticmethod
    def _order_quantities(row, scope, state):
        fields = (
            "id",
            "product_id",
            "ordered_quantity",
            "reserved_quantity",
            "delivered_quantity",
            "returned_quantity",
            "unit",
            "status",
        )
        items = [item for item in row.items if item.tenant_id == scope.tenant_id]
        state["items"] = [
            {key: json_value(getattr(item, key)) for key in fields}
            for item in sorted(items, key=lambda item: item.id)
        ]
        units = {item.unit for item in items if item.unit}
        known = bool(items) and len(units) == 1 and all(item.unit for item in items)
        state["quantity_unit"] = next(iter(units)) if known else None
        for name in (
            "ordered_quantity",
            "reserved_quantity",
            "delivered_quantity",
            "returned_quantity",
        ):
            state[name] = (
                str(
                    sum(
                        (getattr(item, name) or Decimal(0) for item in items),
                        Decimal(0),
                    )
                )
                if known
                else None
            )
        state["remaining_quantity"] = (
            str(Decimal(state["ordered_quantity"]) - Decimal(state["delivered_quantity"]))
            if known
            else None
        )
        state["fulfillment"] = row.fulfillment_state()
        state["due_at"] = None
        state["delay_status"] = "unknown"
        state["delay_reason"] = "authoritative_due_date_not_available"
