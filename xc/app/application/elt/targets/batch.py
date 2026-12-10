"""Attendance, export, and webhook batch ETL target adapters."""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

from app.application.elt.errors import EltError
from app.application.elt.secrets import read_webhook_secret
from app.application.elt.targets.targets_base import (
    PreviewDecision,
    TargetAdapter,
    TargetField,
    json_safe,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.path_io.path_utils import get_app_data_dir


class AttendanceAdapter(TargetAdapter):
    type = "attendance"
    label = "考勤"
    reversible = True
    fields = (
        TargetField("employee_name", "员工姓名", required=True, aliases=("姓名", "员工姓名")),
        TargetField("employee_no", "员工编号", aliases=("工号", "员工工号", "员工编号")),
        TargetField("user_id", "用户ID", aliases=("UserId", "用户ID")),
        TargetField("work_date", "日期", type="date", aliases=("日期", "考勤日期", "workDate")),
        TargetField("clock_in", "上班打卡", aliases=("上班1打卡时间", "上班打卡时间", "上班时间")),
        TargetField("clock_out", "下班打卡", aliases=("下班1打卡时间", "下班打卡时间", "下班时间")),
        TargetField("department", "部门", aliases=("部门",)),
        TargetField("attendance_group", "考勤组", aliases=("考勤组",)),
        TargetField("work_month", "考勤月份", aliases=("work_month",)),
        TargetField("days_in_month", "当月天数", type="integer", aliases=("days_in_month",)),
        TargetField("absent_dates", "缺勤日期", aliases=("absent_dates",)),
        TargetField("present_marked_dates", "标记出勤日期", aliases=("present_marked_dates",)),
        TargetField("unmarked_days", "未标记天数", type="integer", aliases=("unmarked_days",)),
        TargetField("month_notes", "月度备注", aliases=("month_notes",)),
        TargetField("business_id", "业务主键", aliases=("business_id",)),
        TargetField("document_path", "考勤文件", aliases=("document_path",)),
    )
    default_match_keys = ("business_id",)

    @staticmethod
    def _source_file_key(context: dict[str, Any]) -> str:
        source_path = Path(str(context["upload_path"]))
        name = str(context.get("file_name") or source_path.name)
        return f"{context['file_sha256']}:{name}"

    @staticmethod
    def _db_path() -> Path:
        return Path(get_app_data_dir()) / "data" / "mod_dbs" / "taiyangniao-pro.db"

    def _existing_batch(
        self,
        context: dict[str, Any],
    ) -> dict[str, Any] | None:
        import sqlite3

        cache = context.get("_preview_cache")
        cache_key = f"attendance_batch:{self._source_file_key(context)}"
        if isinstance(cache, dict) and cache_key in cache:
            return cast("dict[str, Any] | None", cache[cache_key])
        db_path = self._db_path()
        match = None
        if db_path.is_file():
            try:
                with sqlite3.connect(str(db_path)) as conn:
                    row = conn.execute(
                        """
                        SELECT id, rows_written, imported_at
                        FROM attendance_import_batches
                        WHERE source_file = ?
                        ORDER BY id DESC
                        LIMIT 1
                        """,
                        (self._source_file_key(context),),
                    ).fetchone()
                if row:
                    match = {
                        "batch_id": int(row[0]),
                        "rows_written": int(row[1] or 0),
                        "imported_at": str(row[2] or ""),
                    }
            except sqlite3.OperationalError:
                match = None
        if isinstance(cache, dict):
            cache[cache_key] = match
        return match

    def preview(self, db, data, *, allowed_update_fields, context):
        del allowed_update_fields
        source_path = Path(str(context["upload_path"]))
        if source_path.suffix.lower() not in {".xlsx", ".xlsm"}:
            return PreviewDecision(
                "error",
                reason="unsupported_attendance_file",
                issues=[
                    {
                        "code": "ELT_ATTENDANCE_FILE_INVALID",
                        "field": "document_path",
                        "severity": "error",
                        "message": "考勤仅支持 Excel 工作簿",
                    }
                ],
            )
        payload = data if isinstance(data, dict) else {}
        name = str(payload.get("employee_name") or "").strip()
        if not name and not payload.get("business_id"):
            return PreviewDecision(
                "error",
                reason="attendance_row_invalid",
                issues=[
                    {
                        "code": "ELT_REQUIRED_FIELD_MISSING",
                        "field": "employee_name",
                        "severity": "error",
                        "message": "员工姓名不能为空",
                    }
                ],
            )
        business_id = str(payload.get("business_id") or "")
        cache = context.setdefault("_preview_cache", {})
        seen = cache.setdefault("attendance_business_ids", set())
        repeated_in_input = business_id in seen
        proven_existing = bool(
            isinstance(context.get("attendance_target"), dict)
            and business_id in self._verified_ids(db, context)
        )
        if business_id and (
            repeated_in_input or proven_existing or self._business_written(business_id, context)
        ):
            if not repeated_in_input and business_id not in self._verified_ids(db, context):
                return PreviewDecision(
                    "error",
                    reason="attendance_replay_unverified",
                    issues=[
                        {
                            "code": "ELT_ATTENDANCE_REPLAY_UNVERIFIED",
                            "severity": "error",
                            "field": "business_id",
                            "message": "已有考勤记录无法与当前账号的批次核对，请核对后重新预演",
                        }
                    ],
                )
            return PreviewDecision(
                "skip",
                match_ref=business_id,
                before={"business_id": business_id, "repeated_in_input": repeated_in_input},
                after=payload,
                reason="duplicate_attendance_source",
            )
        identity = json.dumps(
            json_safe(
                {k: v for k, v in payload.items() if k not in {"business_id", "document_path"}}
            ),
            sort_keys=True,
            ensure_ascii=False,
        )
        seen_people = cache.setdefault("attendance_identities", set())
        if name and identity in seen_people:
            return PreviewDecision(
                "skip",
                match_ref=business_id,
                after=payload,
                reason="duplicate_attendance_in_source",
            )
        if business_id:
            seen.add(business_id)
        if name:
            seen_people.add(identity)
        return PreviewDecision("new", after=payload, reason="new_attendance_row")

    def _verified_ids(self, db, context):
        from app.application.elt.attendance_rollback_scope import verified_replay_ids

        cache = context.setdefault("_preview_cache", {})
        if "verified_attendance_ids" not in cache:
            if isinstance(context.get("attendance_target"), dict):
                from app.application.elt.attendance_target_store import verified_business_ids

                cache["verified_attendance_ids"] = verified_business_ids(context)
            else:
                cache["verified_attendance_ids"] = verified_replay_ids(
                    db, self._db_path(), context, self._source_file_key(context)
                )
        return cache["verified_attendance_ids"]

    def require_verified_skips(self, db, run, context):
        from app.application.elt.errors import EltConflict
        from app.application.elt.service_support import load_json
        from app.db.models.elt import EltRunRow

        if not run.skip_rows:
            return
        skipped = db.query(EltRunRow.match_ref, EltRunRow.before_json).filter(
            EltRunRow.run_id == run.id,
            EltRunRow.tenant_id == run.tenant_id,
            EltRunRow.owner_user_id == run.owner_user_id,
            EltRunRow.final_action == "skip",
            EltRunRow.action_overridden.is_(False),
            EltRunRow.match_ref.is_not(None),
        )
        for business_id, raw in skipped:
            before = load_json(raw, {})
            if isinstance(before, dict) and (
                not before.get("business_id") or before.get("repeated_in_input") is True
            ):
                continue
            if business_id not in self._verified_ids(db, context):
                raise EltConflict(
                    "ELT_ATTENDANCE_REPLAY_UNVERIFIED",
                    "已有考勤记录无法与当前账号的批次核对，请重新预演",
                )

    def _business_written(self, business_id: str, context: dict | None = None) -> bool:
        import sqlite3

        target = (context or {}).get("attendance_target")
        if isinstance(target, dict):
            from app.application.elt.attendance_target import scoped_business_id
            from app.application.elt.attendance_target_store import recorded_business_ids

            cache = context.setdefault("_preview_cache", {})
            if "recorded_attendance_ids" not in cache:
                cache["recorded_attendance_ids"] = recorded_business_ids(context)
            if business_id in cache["recorded_attendance_ids"]:
                return True
            db_path = Path(target["db_path"])
            business_id = scoped_business_id(target, business_id)
        else:
            db_path = self._db_path()
        if not db_path.is_file():
            return False
        from app.application.elt.attendance_pipeline import _business_exists

        try:
            with sqlite3.connect(str(db_path)) as conn:
                return _business_exists(conn, business_id)
        except sqlite3.OperationalError:
            return False

    @staticmethod
    def require_complete_selection(
        selected_rows: int, total_rows: int, *, skip_rows: int = 0
    ) -> None:
        del total_rows
        if selected_rows <= 0 and skip_rows <= 0:
            raise EltError(
                "ELT_ATTENDANCE_EMPTY_SELECTION",
                "没有可执行的考勤行；请修正文件并重新预演",
                status_code=409,
            )

    def execute_batch(
        self, rows: Iterable[dict[str, Any]], context: dict[str, Any]
    ) -> dict[str, Any]:
        from app.application.elt.attendance_target import require_context_target
        from app.application.elt.attendance_target_store import finish_output, persist_rows

        source_path = Path(str(context["upload_path"]))
        if source_path.suffix.lower() not in {".xlsx", ".xlsm"}:
            raise EltError("ELT_ATTENDANCE_FILE_INVALID", "考勤仅支持 Excel 工作簿")
        materialized = [row for row in rows if isinstance(row, dict)]
        self.require_complete_selection(
            len(materialized),
            int(context.get("total_rows") or 0),
            skip_rows=int(context.get("skip_rows") or 0),
        )
        target = require_context_target(context)
        if not materialized:
            from app.application.elt.attendance_pipeline import _write_output

            output = _write_output(str(context["run_id"]), [])
            digest = __import__("hashlib").sha256(output.read_bytes()).hexdigest()
            return {
                "receipt": {
                    "source_file": self._source_file_key(context),
                    "target_binding": target,
                    "file_name": output.name,
                    "output_path": str(output),
                    "sha256": digest,
                    "executed": 0,
                    "idempotent_replay": True,
                    "product_rows": 0,
                    "customer_rows": 0,
                },
                "executed": 0,
            }
        result = persist_rows(materialized, context)
        receipt_callback = context.get("batch_receipt_callback")
        if callable(receipt_callback):
            receipt_callback({"receipt": result, "executed": int(result["executed"])})
        result = finish_output(result, materialized, context)
        callback = context.get("progress_callback")
        if callable(callback):
            callback(int(result["executed"]), max(1, len(materialized)))
        return {"receipt": result, "executed": int(result["executed"])}

    def rollback_batch(self, context: dict[str, Any], receipt: dict[str, Any]) -> int:
        import sqlite3

        if (receipt.get("rollback_scope") or {}).get("version") == 2:
            from app.application.elt.attendance_target_store import rollback_rows

            return rollback_rows(context, receipt)
        source_file = str(receipt.get("source_file") or "")
        db_path = Path(str(receipt.get("db_path") or ""))
        if not source_file or not db_path.is_file():
            raise EltError("ELT_ATTENDANCE_ROLLBACK_DATA_MISSING", "考勤撤销依据不存在")
        from app.application.elt.attendance_rollback_scope import (
            has_external_reference,
            source_snapshot,
        )

        scope = receipt.get("rollback_scope")
        if (
            not isinstance(scope, dict)
            or type(scope.get("version")) is not int
            or scope.get("version") != 1
            or scope.get("exclusive_source") is not True
            or not context.get("run_id")
            or scope.get("run_id") != str(context["run_id"])
            or scope.get("source_file") != source_file
            or source_file != self._source_file_key(context)
            or db_path.resolve() != self._db_path().resolve()
            or type(receipt.get("batch_id")) is not int
            or receipt["batch_id"] <= 0
        ):
            raise EltError(
                "ELT_ATTENDANCE_ROLLBACK_SCOPE_UNVERIFIED",
                "考勤撤回缺少本次独占写入证据，未删除任何数据",
                status_code=409,
            )
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("BEGIN IMMEDIATE")
            digest, _ = source_snapshot(conn, source_file)
            batches = conn.execute(
                "SELECT id FROM attendance_import_batches WHERE source_file = ?", (source_file,)
            ).fetchall()
            if batches != [(receipt["batch_id"],)]:
                raise EltError(
                    "ELT_ATTENDANCE_ROLLBACK_SCOPE_UNVERIFIED",
                    "考勤批次归属不明确，未删除任何数据",
                    status_code=409,
                )
            if digest != scope.get("digest") or has_external_reference(conn, source_file):
                raise EltError(
                    "ELT_ATTENDANCE_ROLLBACK_CONCURRENT_CHANGE",
                    "同源考勤已有其他写入或修改，未删除任何数据",
                    status_code=409,
                )
            deleted = 0
            for statement in (
                "DELETE FROM attendance_daily_records WHERE source_file = ?",
                "DELETE FROM attendance_monthly_marks WHERE source_file = ?",
                "DELETE FROM attendance_employees WHERE source_file = ?",
                "DELETE FROM attendance_departments WHERE source_file = ?",
                "DELETE FROM products WHERE source_file = ?",
                "DELETE FROM customers WHERE source_file = ?",
            ):
                cursor = conn.execute(statement, (source_file,))
                deleted += int(cursor.rowcount or 0)
            batch_id = int(receipt.get("batch_id") or 0)
            if batch_id:
                conn.execute(
                    "DELETE FROM attendance_import_batches WHERE id = ? AND source_file = ?",
                    (batch_id, source_file),
                )
            conn.commit()
            return deleted
        except RECOVERABLE_ERRORS:
            conn.rollback()
            raise
        finally:
            conn.close()


class AbnormalAdapter(TargetAdapter):
    """No fixed business table: finish normally and report, never block the batch.

    「未确认模板」不是错误。数据已经进入知识库/模版库；业务侧如实说明没有固定
    业务表，既不写业务行，也不把整批行标成错误挡住执行。
    """

    type = "abnormal"
    label = "未匹配固定业务表"
    reversible = False
    fields = ()
    default_match_keys = ()

    def preview(self, db, data, *, allowed_update_fields, context):
        del db, data, allowed_update_fields, context
        return PreviewDecision(
            "skip",
            reason="no_business_table",
            issues=[
                {
                    "code": "ELT_NO_BUSINESS_TABLE",
                    "field": "template",
                    "severity": "info",
                    "message": "未匹配到固定业务表，未写入业务行；文件已归档到模版库",
                }
            ],
        )

    def execute_batch(
        self, rows: Iterable[dict[str, Any]], context: dict[str, Any]
    ) -> dict[str, Any]:
        del rows
        return {
            "receipt": {
                "message": "未匹配到固定业务表，未写入业务行；文件已归档到模版库",
                "reversible": False,
                "executed": 0,
            },
            "executed": 0,
        }


class ExportAdapter(TargetAdapter):
    reversible = False
    fields = ()
    default_match_keys = ()
    allow_dynamic_fields = True

    def execute_batch(
        self, rows: Iterable[dict[str, Any]], context: dict[str, Any]
    ) -> dict[str, Any]:
        root = Path(get_app_data_dir()).resolve() / "elt" / "exports"
        root.mkdir(parents=True, exist_ok=True)
        suffix = ".csv" if self.type == "export_csv" else ".xlsx"
        path = root / f"elt-{context['run_id']}{suffix}"
        iterator = iter(rows)
        first = next(iterator, None)
        headers = list(context.get("output_headers") or (list(first) if first else []))
        stream = itertools.chain((first,), iterator) if first is not None else iter(())
        total = int(context.get("row_count") or 0)
        if self.type == "export_csv":
            from app.application.elt.result_export import write_csv_result

            written = write_csv_result(
                path,
                headers=headers,
                rows=stream,
                progress=context.get("progress_callback"),
                total=total,
            )
        else:
            from app.application.elt.result_export import columns_for_export, write_xlsx_result

            materialized = list(stream)
            template = context.get("export_template") or {}
            written = write_xlsx_result(
                path,
                columns=columns_for_export(context, first if isinstance(first, dict) else None),
                rows=[row for row in materialized if isinstance(row, dict)],
                sheet_name=str(template.get("sheet_name") or "业务结果"),
                notes=[str(item) for item in context.get("export_notes") or [] if str(item)],
                progress=context.get("progress_callback"),
                total=total,
            )
        written["download_url"] = f"/api/elt/runs/{context['run_id']}/download"
        return {"receipt": written, "executed": int(written["data_rows"])}


class ExportCsvAdapter(ExportAdapter):
    type = "export_csv"
    label = "CSV 导出"


class ExportXlsxAdapter(ExportAdapter):
    type = "export_xlsx"
    label = "Excel 导出"


class WebhookAdapter(TargetAdapter):
    type = "webhook"
    label = "Webhook"
    reversible = False
    fields = ()
    allow_dynamic_fields = True

    def execute_batch(
        self, rows: Iterable[dict[str, Any]], context: dict[str, Any]
    ) -> dict[str, Any]:
        import httpx
        from jsonschema import Draft202012Validator, ValidationError
        from tenacity import Retrying, retry_if_exception_type, stop_after_attempt, wait_exponential

        config = context.get("target_config") or {}
        endpoint = str(config.get("endpoint_url") or "")
        from app.application.elt import targets

        targets._assert_safe_webhook_url(endpoint)
        headers = dict(config.get("headers") or {})
        secret = read_webhook_secret(config.get("secret_ref"))
        if secret:
            headers["Authorization"] = f"Bearer {secret}"
        total = int(context.get("row_count") or 0)
        chunk_count = max(1, (total + 499) // 500)
        iterator = iter(rows)
        receipts: list[dict[str, Any]] = []
        executed = 0

        def delivery_result() -> dict[str, Any]:
            return {
                "receipt": {
                    "chunks": list(receipts),
                    "reversible": False,
                    "executed_rows": executed,
                    # This is the receiver's bounded claim, not independent readback.
                    "business_verified": False,
                },
                "executed": executed,
            }

        with httpx.Client(timeout=10.0, follow_redirects=False) as client:
            for index in range(chunk_count):
                chunk = list(itertools.islice(iterator, 500))
                if not chunk and not context.get("connectivity_test"):
                    break
                idempotency_key = f"{context['run_id']}:{index}"
                payload = {
                    "run_id": context["run_id"],
                    "chunk_index": index,
                    "chunk_count": chunk_count,
                    "idempotency_key": idempotency_key,
                    "rows": json_safe(chunk),
                }
                # An idempotency header is not evidence that the receiver honors
                # it. Retry only failures that precede sending the request body.
                retry = Retrying(
                    retry=retry_if_exception_type(
                        (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
                    ),
                    stop=stop_after_attempt(3),
                    wait=wait_exponential(multiplier=1, max=2),
                    reraise=True,
                )
                try:
                    response = retry(
                        client.post,
                        endpoint,
                        json=payload,
                        headers={**headers, "Idempotency-Key": idempotency_key},
                    )
                except httpx.HTTPError as exc:
                    raise EltError(
                        "ELT_WEBHOOK_DELIVERY_FAILED",
                        f"Webhook 第 {index + 1} 个分片未取得可靠回执，请核对接收方结果",
                        status_code=502,
                    ) from exc
                if not 200 <= response.status_code < 300:
                    raise EltError(
                        "ELT_WEBHOOK_DELIVERY_FAILED",
                        f"Webhook 第 {index + 1} 个分片未取得可靠回执，请核对接收方结果",
                        status_code=502,
                    )
                receipt: dict[str, Any] = {
                    "chunk_index": index,
                    "status_code": response.status_code,
                }
                if not context.get("connectivity_test"):
                    expected = {
                        "run_id": ("string", str(context["run_id"])),
                        "chunk_index": ("integer", index),
                        "idempotency_key": ("string", idempotency_key),
                        "executed_rows": ("integer", len(chunk)),
                        "committed": ("boolean", True),
                    }
                    try:
                        if response.status_code not in {200, 201}:
                            raise ValueError("response is acceptance only")
                        proof = response.json()
                        Draft202012Validator(
                            {
                                "type": "object",
                                "required": list(expected),
                                "properties": {
                                    **{
                                        key: {"type": kind, "const": value}
                                        for key, (kind, value) in expected.items()
                                    },
                                    "success": {"const": True},
                                },
                            }
                        ).validate(proof)
                    except (ValueError, ValidationError) as exc:
                        raise EltError(
                            "ELT_WEBHOOK_RECEIPT_UNVERIFIED",
                            f"Webhook 第 {index + 1} 个分片缺少匹配的提交回执，请核对接收方结果",
                            status_code=502,
                        ) from exc
                    receipt["receipt"] = {key: proof[key] for key in expected}
                receipts.append(receipt)
                executed += len(chunk)
                receipt_callback = context.get("batch_receipt_callback")
                if not context.get("connectivity_test") and callable(receipt_callback):
                    # Persist this validated ACK before another external effect.
                    # A failed save must stop here, without dispatching the next chunk.
                    receipt_callback(delivery_result())
                callback = context.get("progress_callback")
                if callable(callback):
                    callback(executed, total)
        return delivery_result()
