"""Reporting and document-generation workflows for shipment application service."""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from typing import Any, cast
from uuid import uuid4

from app.application.ports import (
    ShipmentDocumentGeneratorPort,
    ShipmentRecordQueryPort,
    ShipmentRecordStorePort,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _shipment_document(parsed_data: Any) -> dict[str, Any]:
    if isinstance(parsed_data, dict):
        parsed = parsed_data
    else:
        try:
            import json

            parsed = json.loads(parsed_data or "{}")
        except (TypeError, ValueError):
            return {}
    document = parsed.get("document") if isinstance(parsed, dict) else None
    return document if isinstance(document, dict) else {}


class ShipmentDocumentWorkflowMixin:
    _document_generator: ShipmentDocumentGeneratorPort | None
    _record_store: ShipmentRecordStorePort | None
    _record_query: ShipmentRecordQueryPort | None

    def get_shipment_records(
        self, unit_name: str | None = None, *, limit: int = 100
    ) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _reused_shipment_document(self, order_number: str | None) -> dict[str, Any] | None:
        """同一租户、同一订单编号已有发货单时直接交回，不再写第二张。"""
        number = str(order_number or "").strip()
        if not number:
            return None
        if self._record_query is None:
            return None
        try:
            row = self._record_query.find_document_by_order_number(number)
        except RECOVERABLE_ERRORS:
            logger.exception("Cannot establish whether shipment document already exists")
            return {
                "success": False,
                "error_code": "SHIPMENT_LOOKUP_FAILED",
                "message": "无法核对已有发货单，请稍后重试",
            }
        if row is None:
            return None
        # Editing a shipment does not grant permission to download existing files.
        # Keep this receipt opaque; the normal download route enforces view access.
        return {
            "success": True,
            "duplicate": True,
            "order_number": number,
            "message": "该订单编号已有发货单，未重复生成；请从出货记录查看",
        }

    def record_created_shipment(
        self,
        *,
        unit_name: str,
        items: list[dict[str, Any]],
        contact_person: str = "",
        contact_phone: str = "",
    ) -> dict[str, Any]:
        _ = contact_person or contact_phone
        if self._record_store is None:
            return {"success": False, "message": "record_store 未配置"}
        from app.domain.shipment.shipment_quantities import (
            ShipmentQuantityValidationError,
            validate_shipment_products,
        )

        try:
            validate_shipment_products(items)
        except ShipmentQuantityValidationError as exc:
            return exc.result()
        return self._record_store.record_document_generation(
            unit_name=unit_name,
            unit_id=None,
            products=items,
            document_result={"doc_name": unit_name},
            raw_text="source=business_shipment_create",
        )

    def export_shipment_records(
        self,
        unit_name: str | None = None,
        template_id: str | None = None,
        status_filter: str | None = None,
        layout_owner_user_id: int | None = None,
        layout_tenant_id: int | None = None,
        runtime_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        导出出货记录为 Excel 文件。
        说明：该功能偏 I/O/报表层，仍放在 application 层做编排。
        """
        try:
            from openpyxl import Workbook

            from app.utils.excel.template_export_utils import fill_workbook_from_template
            from app.utils.path_io.path_utils import get_data_dir

            records = self.get_shipment_records(unit_name)
            normalized_status = str(status_filter or "").strip().lower()
            if normalized_status:
                if normalized_status in ("printed", "已打印"):
                    records = [
                        r
                        for r in records
                        if str(r.get("status") or "").strip().lower() == "printed"
                    ]
                elif normalized_status in ("pending", "未打印"):
                    records = [
                        r
                        for r in records
                        if str(r.get("status") or "").strip().lower() in ("pending", "")
                    ]

            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            unit_prefix = re.sub(r"[^\w\u4e00-\u9fff-]", "_", unit_name or "all")[:80]
            unit_prefix += "_" + uuid4().hex
            filename = f"shipment_records_{unit_prefix}_{timestamp}.xlsx"

            export_dir = os.path.join(get_data_dir(), "exports")
            os.makedirs(export_dir, exist_ok=True)
            file_path = os.path.join(export_dir, filename)
            if str(template_id or "").startswith("etl:"):
                return self._export_saved_delivery_note(
                    records,
                    template_id=str(template_id),
                    file_path=file_path,
                    filename=filename,
                    layout_owner_user_id=layout_owner_user_id,
                    layout_tenant_id=layout_tenant_id,
                )
            template_path = None
            if template_id:
                try:
                    from app.application import get_template_app_service

                    templates = (get_template_app_service().get_templates() or {}).get(
                        "templates"
                    ) or []
                    target = next(
                        (t for t in templates if str(t.get("id")) == str(template_id)), None
                    )
                    if not target:
                        return {
                            "success": False,
                            "message": "导出失败：所选模板不存在，请重新选择模板",
                            "file_path": None,
                            "filename": None,
                            "count": 0,
                        }
                    target_scope = str(target.get("business_scope") or "").strip()
                    target_type = str(target.get("template_type") or "").strip()
                    if (
                        target_scope
                        and target_scope != "shipmentRecords"
                        and target_type != "出货记录"
                    ):
                        return {
                            "success": False,
                            "message": "导出失败：所选模板不属于出货记录范围，请重新选择",
                            "file_path": None,
                            "filename": None,
                            "count": 0,
                        }
                    candidate_path = str(
                        target.get("path") or target.get("file_path") or ""
                    ).strip()
                    if not candidate_path:
                        return {
                            "success": False,
                            "message": "导出失败：所选模板未绑定 Excel 文件，请先在业务对接中上传并替换",
                            "file_path": None,
                            "filename": None,
                            "count": 0,
                        }
                    if not os.path.exists(candidate_path):
                        return {
                            "success": False,
                            "message": "导出失败：所选模板文件不存在，请重新上传模板后重试",
                            "file_path": None,
                            "filename": None,
                            "count": 0,
                        }
                    template_path = candidate_path
                    preview_data = (
                        target.get("preview_data")
                        if isinstance(target.get("preview_data"), dict)
                        else {}
                    )
                    business_rules = (
                        target.get("business_rules")
                        if isinstance(target.get("business_rules"), dict)
                        else {}
                    )
                    template_sheet_name = str(
                        preview_data.get("selected_sheet_name")
                        or business_rules.get("selected_sheet_name")
                        or preview_data.get("sheet_name")
                        or ""
                    ).strip()
                except RECOVERABLE_ERRORS:
                    logger.exception("读取出货记录模板信息失败")
                    return {
                        "success": False,
                        "message": "导出失败：读取模板信息异常",
                        "file_path": None,
                        "filename": None,
                        "count": 0,
                    }

            if template_path:
                header_alias = {
                    "purchase_unit": ["购买单位", "单位"],
                    "product_name": ["产品名称", "品名"],
                    "model_number": ["型号", "产品型号"],
                    "quantity_kg": ["数量", "数量/KG", "数量(kg)"],
                    "quantity_tins": ["数量/件", "数量/桶"],
                    "tin_spec": ["规格"],
                    "unit_price": ["单价", "单价/元"],
                    "amount": ["金额", "金额/元"],
                    "status": ["状态"],
                    "created_at": ["创建时间"],
                    "printed_at": ["打印时间"],
                    "printer_name": ["打印机"],
                }
                wb = fill_workbook_from_template(
                    template_path=template_path,
                    records=records,
                    field_alias_map=header_alias,
                    sheet_name=template_sheet_name or "出货记录",
                    clear_existing_data_rows_all_columns=True,
                    truncate_rows_after_data_area=True,
                    clear_rows_above_header=True,
                )
                # Export is delivered as shipment records only. Remove other worksheets
                # to avoid carrying historical/template auxiliary data into result file.
                used_sheet = (template_sheet_name or "出货记录").strip()
                if used_sheet not in wb.sheetnames and wb.sheetnames:
                    used_sheet = wb.sheetnames[0]
                for sheet in list(wb.sheetnames):
                    if sheet != used_sheet and len(wb.sheetnames) > 1:
                        wb.remove(wb[sheet])
            else:
                wb = Workbook()
                ws = wb.active
                if ws is None:
                    ws = wb.create_sheet("出货记录")
                else:
                    ws.title = "出货记录"

                headers = [
                    "ID",
                    "购买单位",
                    "产品名称",
                    "型号",
                    "数量 (KG)",
                    "数量 (桶)",
                    "规格",
                    "单价",
                    "金额",
                    "状态",
                    "创建时间",
                    "打印时间",
                    "打印机",
                ]
                ws.append(headers)

                for r in records:
                    ws.append(
                        [
                            r.get("id"),
                            r.get("purchase_unit") or "",
                            r.get("product_name") or "",
                            r.get("model_number") or "",
                            r.get("quantity_kg") or 0,
                            r.get("quantity_tins") or 0,
                            r.get("tin_spec") or "",
                            r.get("unit_price") or 0,
                            r.get("amount") or 0,
                            r.get("status") or "",
                            (
                                created_at.strftime("%Y-%m-%d %H:%M:%S")
                                if (created_at := r.get("created_at")) is not None
                                and hasattr(created_at, "strftime")
                                else ""
                            ),
                            (
                                printed_at.strftime("%Y-%m-%d %H:%M:%S")
                                if (printed_at := r.get("printed_at")) is not None
                                and hasattr(printed_at, "strftime")
                                else ""
                            ),
                            r.get("printer_name") or "",
                        ]
                    )
                ws.append(
                    [
                        "合计",
                        "",
                        "",
                        "",
                        sum(float(r.get("quantity_kg") or 0) for r in records),
                        sum(float(r.get("quantity_tins") or 0) for r in records),
                        "",
                        "",
                        sum(float(r.get("amount") or 0) for r in records),
                        "",
                        "",
                        "",
                        "",
                    ]
                )
            artifacts = []
            context = runtime_context or {}
            if context.get("run_id"):
                from io import BytesIO

                from app.application.agent_orchestrator.artifact_files import (
                    artifact_path,
                    store_scoped_run_file,
                )

                content = BytesIO()
                wb.save(content)
                artifact = store_scoped_run_file(content.getvalue(), name=filename, context=context)
                artifacts.append(artifact)
                file_path = str(artifact_path(context["run_id"], artifact["artifact_id"]))
            else:
                wb.save(file_path)
            wb.close()
            result: dict[str, Any] = {
                "success": True,
                "file_path": str(file_path),
                "filename": filename,
                "count": len(records),
                "template_used": template_path or "",
            }
            if artifacts:
                result["artifacts"] = artifacts
            return result
        except RECOVERABLE_ERRORS:
            logger.exception("导出出货记录失败")
            return {
                "success": False,
                "message": "导出失败，请稍后重试",
                "file_path": None,
                "filename": None,
                "count": 0,
            }

    @staticmethod
    def _export_saved_delivery_note(
        records: list[dict[str, Any]],
        *,
        template_id: str,
        file_path: str,
        filename: str,
        layout_owner_user_id: int | None,
        layout_tenant_id: int | None,
    ) -> dict[str, Any]:
        """Fill the owner's saved 送货单 layout instead of the generic ledger."""
        from app.application.elt.errors import EltError
        from app.application.elt.shipment_layout_fill import (
            fill_delivery_note_file,
            resolve_owned_shipment_layout,
        )

        failure = {
            "success": False,
            "file_path": None,
            "filename": None,
            "count": 0,
        }
        layout = resolve_owned_shipment_layout(
            template_id,
            tenant_id=layout_tenant_id,
            owner_user_id=layout_owner_user_id,
        )
        if layout is None:
            return {**failure, "message": "导出失败：所选模板不存在，请重新选择模板"}
        ordered = sorted(records, key=lambda row: int(row.get("id") or 0))
        try:
            fill_delivery_note_file(layout, ordered, file_path)
        except EltError:
            logger.exception("填充送货单版式失败")
            return {**failure, "message": "导出失败：送货单版式无法填充"}
        return {
            "success": True,
            "file_path": str(file_path),
            "filename": filename,
            "count": len(ordered),
            "template_used": template_id,
        }

    def generate_shipment_document(
        self,
        *,
        unit_name: str,
        products: list[dict[str, Any]],
        date: str | None = None,
        template_name: str | None = None,
        order_number: str | None = None,
        template_id: str | None = None,
        preferred_template: str | None = None,
        intent: str = "shipment_generate",
        allow_products_from_db: bool = False,
        strict_template: bool | None = None,
        raw_text: str = "",
    ) -> dict[str, Any]:
        """生成发货单文档（用例编排）。

        未指定模版时从模版库按意图 / 客户 / 偏好解析默认模版，闭合
        ingest → templates → 打单 断点。
        """
        if not self._document_generator:
            return {
                "success": False,
                "message": "document_generator 未配置",
                "error_code": "DOCUMENT_GENERATOR_MISSING",
                "doc_name": None,
                "file_path": None,
            }
        reused = self._reused_shipment_document(order_number)
        if reused is not None:
            return reused

        products_source = "request"
        product_rows = list(products or [])
        if not product_rows and allow_products_from_db:
            from app.application.shipment_template_resolve import resolve_products_for_unit

            product_rows = resolve_products_for_unit(unit_name)
            if product_rows:
                products_source = "db_latest_shipment"
        if not product_rows:
            return {
                "success": False,
                "message": "产品列表不能为空",
                "error_code": "PRODUCTS_REQUIRED",
                "doc_name": None,
                "file_path": None,
            }

        from app.domain.shipment.shipment_quantities import (
            ShipmentQuantityValidationError,
            validate_shipment_products,
        )

        try:
            validate_shipment_products(product_rows)
        except ShipmentQuantityValidationError as exc:
            return exc.result()

        from app.application.shipment_template_resolve import (
            resolve_shipment_template,
            shipment_template_strict_enabled,
        )

        strict = shipment_template_strict_enabled(strict_template)
        resolved_template = template_name
        template_meta: dict[str, Any] = {}
        try:
            resolved = resolve_shipment_template(
                template_id=template_id,
                template_name=template_name,
                preferred=preferred_template,
                unit_name=unit_name,
                intent=intent,
                strict=strict,
                log_usage=False,
            )
            template_meta = resolved
            if resolved.get("path"):
                resolved_template = str(resolved["path"])
            elif strict and not str(template_name or "").strip():
                return {
                    "success": False,
                    "message": "未找到可用发货单模版，请先入库或指定 template_id",
                    "error_code": resolved.get("error_code") or "TEMPLATE_NOT_FOUND",
                    "template_resolution": {
                        "template_id": resolved.get("template_id"),
                        "template_name": resolved.get("template_name"),
                        "reason": resolved.get("reason"),
                        "error_code": resolved.get("error_code"),
                    },
                    "doc_name": None,
                    "file_path": None,
                }
        except RECOVERABLE_ERRORS:
            logger.exception("模版库解析失败，回退 legacy")
            if strict:
                return {
                    "success": False,
                    "message": "模版解析失败，请稍后重试",
                    "error_code": "TEMPLATE_RESOLVE_FAILED",
                    "doc_name": None,
                    "file_path": None,
                }

        result = self._document_generator.generate(
            unit_name=unit_name,
            products=product_rows,
            date=date,
            template_name=resolved_template,
            order_number=order_number,
        )
        if isinstance(result, dict):
            result["products_source"] = products_source
            if template_meta:
                result["template_resolution"] = {
                    "template_id": template_meta.get("template_id"),
                    "template_name": template_meta.get("template_name"),
                    "template_type": template_meta.get("template_type"),
                    "source": template_meta.get("source"),
                    "reason": template_meta.get("reason"),
                    "path": template_meta.get("path"),
                    "score": template_meta.get("score"),
                    "error_code": template_meta.get("error_code"),
                    "ok": template_meta.get("ok"),
                }
                if result.get("success") and template_meta.get("template_id"):
                    try:
                        from app.application.shipment_template_resolve import log_template_usage

                        log_template_usage(
                            str(template_meta.get("template_id")),
                            action="generate",
                            result_text=(
                                f"{template_meta.get('reason')}|unit={unit_name}|"
                                f"ok={bool(result.get('success'))}"
                            ),
                        )
                    except RECOVERABLE_ERRORS:
                        pass
        if result.get("success") and self._record_store:
            try:
                record_products = result.get("parsed_products") or product_rows
                record_result = self._record_store.record_document_generation(
                    unit_name=result.get("purchase_unit") or unit_name,
                    unit_id=result.get("unit_id"),
                    products=record_products,
                    document_result=result,
                    raw_text=str(raw_text or ""),
                )
                record_id = (record_result or {}).get("record_id")
                if record_id and (record_result or {}).get("success") is not False:
                    # 向前兼容：历史前端把 order_id 当作 shipment_records 主键使用。
                    result["record_id"] = record_id
                    result["order_id"] = record_id
                    result["record_persistence"] = {"status": "completed", "record_id": record_id}
                else:
                    result["record_persistence"] = {
                        "status": "failed"
                        if (record_result or {}).get("success") is False
                        else "unknown",
                        "error_code": (record_result or {}).get("error_code")
                        or "record_not_confirmed",
                    }
            except RECOVERABLE_ERRORS:
                # Preserve the generated document while exposing that its business
                # record was not confirmed. A lost post-commit receipt is unknown.
                result["record_persistence"] = {
                    "status": "unknown",
                    "error_code": "record_persistence_unavailable",
                }
        return cast("dict[str, Any]", result)
