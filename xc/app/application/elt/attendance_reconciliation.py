"""Project an original committed attendance receipt without replaying a writer."""

from __future__ import annotations

from pathlib import Path

from app.application.elt.attendance_target import TARGET_KEY, execution_row, verify_target
from app.application.elt.attendance_target_store import (
    finish_output,
    matches_original_receipt,
    read_original_receipt,
    read_rollback_receipt,
)
from app.application.elt.errors import EltConflict
from app.application.elt.preview_confirmation import REVIEW_KEY, execution_plan_sha256
from app.application.elt.service_preview_helpers import row_context
from app.application.elt.service_support import dump_json, load_json, utcnow
from app.db.models.elt import EltRun, EltRunRow
from app.domain.workflow.elt_receipts import CONFIRMATION_KEY


def reconcile_original_receipt(db, run, upload) -> bool:
    """Only an unknown original batch with its unchanged approval may settle.

    The installed target is opened read-only. No data writer, ownership migration,
    retry, or historical owner inference is reachable from this path.
    """
    if (
        run.target_type != "attendance"
        or run.status != "outcome_unknown"
        or run.operation_kind not in {"batch_execute", "batch_rollback"}
        or not run.operation_token
    ):
        return False
    rolling_back = run.operation_kind == "batch_rollback"
    if run.rollback_status != ("outcome_unknown" if rolling_back else None):
        return False
    draft = load_json(run.draft_json, {})
    if not isinstance(draft.get(TARGET_KEY), dict):
        return False
    summary = load_json(run.summary_json, {})
    confirmation = summary.get(CONFIRMATION_KEY)
    review = summary.get(REVIEW_KEY)
    if (
        not isinstance(confirmation, dict)
        or not isinstance(review, dict)
        or type(confirmation.get("valid_rows_only")) is not bool
        or not confirmation.get("preview_revision")
        or confirmation.get("preview_revision") != review.get("revision")
        or confirmation.get("plan_sha256") != execution_plan_sha256(db, run)
    ):
        raise EltConflict("ELT_PREVIEW_CHANGED", "原考勤确认内容已变化，无法对账")
    verify_target(db, draft[TARGET_KEY], tenant_id=run.tenant_id, owner_user_id=run.owner_user_id)
    context = row_context(run, upload, 0)
    receipt = read_rollback_receipt(context) if rolling_back else read_original_receipt(context)
    if receipt is None:
        return False
    rows = (
        db.query(EltRunRow)
        .filter(
            EltRunRow.run_id == run.id,
            EltRunRow.tenant_id == run.tenant_id,
            EltRunRow.owner_user_id == run.owner_user_id,
            EltRunRow.final_action.in_(["new", "update"]),
        )
        .order_by(EltRunRow.id)
        .all()
    )
    if not rows or receipt.get("executed") != len(rows):
        raise EltConflict("ELT_ATTENDANCE_RECEIPT_CHANGED", "原考勤回执行数与确认范围不符")
    # This validates the complete original request hash and a single target read
    # snapshot before producing the workbook from those committed rows.
    recovered_at = utcnow()
    if rolling_back:
        host_receipt = load_json(run.receipt_json, {})
        if not matches_original_receipt(host_receipt, receipt):
            raise EltConflict("ELT_ATTENDANCE_RECEIPT_CHANGED", "撤回回执与原运行不一致")
        receipt = {
            **host_receipt,
            "rollback": {"status": "completed", "rows": len(rows), "at": recovered_at.isoformat()},
        }
    else:
        receipt = finish_output(receipt, [execution_row(row) for row in rows], context)
        receipt.update(
            {
                "target_type": "attendance",
                "executed_rows": len(rows),
                "new_rows": run.new_rows,
                "update_rows": run.update_rows,
                "skip_rows": run.skip_rows,
                "error_rows": run.error_rows,
                "partial": bool(run.error_rows),
                "reversible": True,
                "rows_written": True,
            }
        )
    token = run.operation_token
    changed = (
        db.query(EltRun)
        .filter(
            EltRun.id == run.id,
            EltRun.tenant_id == run.tenant_id,
            EltRun.owner_user_id == run.owner_user_id,
            EltRun.status == "outcome_unknown",
            EltRun.operation_kind == run.operation_kind,
            EltRun.operation_token == token,
            EltRun.rollback_status == "outcome_unknown"
            if rolling_back
            else EltRun.rollback_status.is_(None),
        )
        .update(
            {
                EltRun.status: "partial" if run.error_rows else "completed",
                EltRun.stage: "partial" if run.error_rows else "completed",
                EltRun.progress: 100,
                EltRun.executed_rows: len(rows),
                EltRun.receipt_json: dump_json(receipt),
                EltRun.executed_at: run.executed_at or utcnow(),
                EltRun.error_code: None,
                EltRun.error_message: None,
                EltRun.operation_kind: None,
                EltRun.operation_token: None,
                EltRun.operation_lease_until: None,
                **(
                    {EltRun.rollback_status: "completed", EltRun.rolled_back_at: recovered_at}
                    if rolling_back
                    else {}
                ),
            },
            synchronize_session=False,
        )
    )
    if changed != 1:
        db.rollback()
        if not rolling_back:
            Path(receipt["output_path"]).unlink(missing_ok=True)
        db.refresh(run)
        return False
    for row in rows:
        row.execution_status = "rolled_back" if rolling_back else "success"
        row.execution_error_code = row.execution_error_message = None
    db.commit()
    db.refresh(run)
    return True
