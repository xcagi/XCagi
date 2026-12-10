"""ETL run history, row pagination, and retention."""

from __future__ import annotations

import logging
from datetime import UTC, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.application.elt.errors import EltConflict, EltError
from app.application.elt.operation_owner import recover_stale_owner
from app.application.elt.preview_confirmation import REVIEW_KEY, preview_revision
from app.application.elt.service_support import (
    SUBMITTED,
    SUBMITTED_LOCK,
    load_json,
    utcnow,
)
from app.application.elt.service_uploads import discard_stored_upload
from app.db.models.elt import EltRun, EltRunRow, EltUpload
from app.utils.path_io.path_utils import get_app_data_dir

logger = logging.getLogger(__name__)


class HistoryServiceMixin:
    if TYPE_CHECKING:
        _owned_run: Any
        _owned_upload_record: Any

    def get_run(self, db: Session, *, run_id: str, owner_user_id: int) -> dict[str, Any]:
        run = self._owned_run(db, run_id, owner_user_id)
        recover_stale_owner(db, run)
        if self._execution_is_stale(run):
            from app.application.elt.audit import note_interrupted

            note_interrupted(db, run)
            db.commit()
        upload = self._owned_upload_record(db, run.upload_id, owner_user_id)
        if run.target_type == "attendance" and run.status == "outcome_unknown":
            from app.application.elt.attendance_reconciliation import reconcile_original_receipt

            try:
                reconcile_original_receipt(db, run, upload)
            except EltError:
                logger.info("Attendance receipt remains unresolved for run %s", run.id)
        return self.run_dict(
            run,
            file_name=upload.file_name,
            batch_id=upload.batch_id,
            relative_path=upload.relative_path,
        )

    def list_runs(
        self,
        db: Session,
        *,
        owner_user_id: int,
        limit: int = 50,
        batch_id: str | None = None,
    ) -> list[dict[str, Any]]:
        self.cleanup_retention(db, owner_user_id=owner_user_id)
        # Template classification records have their own versioned history;
        # they are not executable ETL runs and must not appear in this list.
        query = db.query(EltRun).filter(
            EltRun.owner_user_id == owner_user_id,
            EltRun.target_type != "template_classification",
        )
        if batch_id:
            query = query.join(EltUpload, EltUpload.id == EltRun.upload_id).filter(
                EltUpload.owner_user_id == owner_user_id,
                EltUpload.batch_id == batch_id,
            )
        rows = query.order_by(EltRun.created_at.desc()).limit(min(max(limit, 1), 500)).all()
        interrupted = False
        for run in rows:
            recover_stale_owner(db, run)
            if self._execution_is_stale(run):
                from app.application.elt.audit import note_interrupted

                note_interrupted(db, run)
                interrupted = True
        if interrupted:
            db.commit()
        upload_ids = {run.upload_id for run in rows}
        uploads = {
            upload.id: upload
            for upload in db.query(EltUpload)
            .filter(
                EltUpload.owner_user_id == owner_user_id,
                EltUpload.id.in_(upload_ids),
            )
            .all()
        }
        result: list[dict[str, Any]] = []
        for run in rows:
            upload = uploads.get(run.upload_id)
            result.append(
                self.run_dict(
                    run,
                    file_name=upload.file_name if upload else None,
                    batch_id=upload.batch_id if upload else None,
                    relative_path=upload.relative_path if upload else None,
                )
            )
        return result

    def cleanup_retention(self, db: Session, *, owner_user_id: int) -> dict[str, int]:
        now = utcnow()
        upload_root = (Path(get_app_data_dir()).resolve() / "elt" / "uploads").resolve()
        removed_files = 0
        expired_uploads = (
            db.query(EltUpload)
            .filter(
                EltUpload.owner_user_id == owner_user_id,
                EltUpload.expires_at.is_not(None),
                EltUpload.expires_at < now,
                EltUpload.storage_path != "",
            )
            .all()
        )
        for upload in expired_uploads:
            path = Path(upload.storage_path).resolve()
            if upload_root in path.parents and path.is_file():
                discard_stored_upload(path)
                removed_files += 1
            upload.storage_path = ""

        cutoff = now - timedelta(days=90)
        old_runs = (
            db.query(EltRun)
            .filter(
                EltRun.owner_user_id == owner_user_id,
                EltRun.created_at < cutoff,
            )
            .all()
        )
        old_run_ids = [run.id for run in old_runs]
        removed_rows = 0
        if old_run_ids:
            removed_rows = (
                db.query(EltRunRow)
                .filter(
                    EltRunRow.owner_user_id == owner_user_id,
                    EltRunRow.run_id.in_(old_run_ids),
                )
                .delete(synchronize_session=False)
            )
            for run in old_runs:
                if run.reversible and run.rollback_status != "completed":
                    run.reversible = False
                    run.rollback_status = "expired"
        if removed_files or removed_rows or old_runs:
            db.commit()
        return {"removed_upload_files": removed_files, "removed_run_rows": removed_rows}

    @staticmethod
    def _execution_is_stale(run: EltRun) -> bool:
        if run.operation_token:
            return False
        if run.status != "executing" or run.updated_at is None:
            return False
        with SUBMITTED_LOCK:
            if run.id in SUBMITTED:
                return False
        updated = run.updated_at
        if updated.tzinfo is None:
            updated = updated.replace(tzinfo=UTC)
        return updated < utcnow() - timedelta(minutes=5)

    def run_dict(
        self,
        run: EltRun,
        *,
        file_name: str | None = None,
        batch_id: str | None = None,
        relative_path: str | None = None,
    ) -> dict[str, Any]:
        details = load_json(run.summary_json, {})
        details.pop(REVIEW_KEY, None)
        return {
            "id": run.id,
            "upload_id": run.upload_id,
            "file_name": str(file_name or details.get("file_name") or ""),
            "batch_id": batch_id or details.get("batch_id"),
            "relative_path": str(relative_path or details.get("relative_path") or file_name or ""),
            "file_sha256": run.file_sha256,
            "template_id": run.template_id,
            "template_version_id": run.template_version_id,
            "target_type": run.target_type,
            "status": run.status,
            "preview_revision": preview_revision(run),
            "stage": run.stage,
            "progress": run.progress,
            "total_rows": run.total_rows,
            "processed_rows": run.processed_rows,
            "summary": {
                "new": run.new_rows,
                "update": run.update_rows,
                "skip": run.skip_rows,
                "error": run.error_rows,
                "executed": run.executed_rows,
            },
            "details": details,
            "source_features": load_json(run.source_features_json, {}),
            "draft": load_json(run.draft_json, {}),
            "receipt": load_json(run.receipt_json, {}),
            "reversible": run.reversible,
            "rollback_status": run.rollback_status,
            "error": (
                {"code": run.error_code, "message": run.error_message} if run.error_code else None
            ),
            "created_at": run.created_at.isoformat() if run.created_at else None,
            "updated_at": run.updated_at.isoformat() if run.updated_at else None,
            "confirmed_at": run.confirmed_at.isoformat() if run.confirmed_at else None,
            "executed_at": run.executed_at.isoformat() if run.executed_at else None,
        }

    def get_rows(
        self,
        db: Session,
        *,
        run_id: str,
        owner_user_id: int,
        page: int,
        page_size: int,
        action: str | None = None,
        source_sheet: str | None = None,
        source_row: int | None = None,
    ) -> dict[str, Any]:
        run = self._owned_run(db, run_id, owner_user_id)
        revision = preview_revision(run)
        query = db.query(EltRunRow).filter(
            EltRunRow.run_id == run_id, EltRunRow.owner_user_id == owner_user_id
        )
        if action:
            query = query.filter(EltRunRow.final_action == action)
        if source_sheet:
            query = query.filter(EltRunRow.source_sheet == source_sheet)
        if source_row is not None:
            query = query.filter(EltRunRow.source_row == source_row)
        total = query.count()
        rows = (
            query.order_by(EltRunRow.id)
            .offset((max(page, 1) - 1) * page_size)
            .limit(page_size)
            .all()
        )
        items = [self.row_dict(row) for row in rows]
        db.refresh(run)
        if preview_revision(run) != revision:
            raise EltConflict("ELT_PREVIEW_CHANGED", "预演内容已变化，请刷新当前预演")
        return {
            "page": max(page, 1),
            "page_size": page_size,
            "total": total,
            "items": items,
            "preview_revision": revision,
        }

    def row_dict(self, row: EltRunRow) -> dict[str, Any]:
        provenance = load_json(row.provenance_json, {})
        return {
            "id": row.id,
            "source_sheet": row.source_sheet,
            "source_row": row.source_row,
            "source": load_json(row.source_json, {}),
            "normalized": load_json(row.normalized_json, {}),
            "provenance": provenance,
            **(
                {"customer_display_name": provenance["customer_display_name"]}
                if provenance.get("customer_display_name")
                else {}
            ),
            "validation_issues": load_json(row.validation_json, []),
            "llm_suggestion": load_json(row.llm_suggestion_json, {}),
            "suggested_action": row.suggested_action,
            "final_action": row.final_action,
            "action_overridden": row.action_overridden,
            "match_ref": row.match_ref,
            "before": load_json(row.before_json, {}),
            "after": load_json(row.after_json, {}),
            "execution_status": row.execution_status,
            "execution_error": (
                {
                    "code": row.execution_error_code,
                    "message": row.execution_error_message,
                }
                if row.execution_error_code
                else None
            ),
        }
