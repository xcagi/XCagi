from __future__ import annotations

import json
import logging

from app.application.template_mutation_receipt import record_template_mutation
from app.domain.shared_services.document_templates.renderer import (
    _parse_json_dict,
    _parse_json_list,
)
from app.domain.shared_services.document_templates.variables import (
    _infer_business_scope,
    _validate_required_terms,
)
from app.http.json_response import json_response
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


def _j(data: dict, status: int = 200):
    return json_response(data, status)


def _normalize_db_template_id(raw_id):
    value = str(raw_id or "").strip()
    if not value:
        return None
    if value.startswith("db:"):
        value = value.split(":", 1)[1].strip()
    if value.isdigit():
        return int(value)
    return None


def _ensure_template_tables_ready():
    try:
        from app.db.init_db import init_template_tables
        from app.infrastructure.templates.tenant_scope import ensure_templates_tenant_column

        init_template_tables()
        ensure_templates_tenant_column()
    except RECOVERABLE_ERRORS as e:
        logger.warning("确保模板表结构失败: %s", e)


def _build_template_payload_from_row(row):
    analyzed_data = _parse_json_dict(getattr(row, "analyzed_data", None))
    business_rules = _parse_json_dict(getattr(row, "business_rules", None))
    business_scope = str(
        business_rules.get("business_scope")
        or analyzed_data.get("business_scope")
        or _infer_business_scope(getattr(row, "template_type", ""))
        or ""
    ).strip()
    fields = analyzed_data.get("fields")
    if not isinstance(fields, list):
        fields = _parse_json_list(getattr(row, "editable_config", None))
    preview_data = analyzed_data.get("preview_data")
    if not isinstance(preview_data, dict):
        preview_data = {}
    category = str(analyzed_data.get("category") or "").strip().lower()
    if category not in ("excel", "word", "pptx", "pdf", "csv", "label"):
        category = "excel"
    return {
        "id": f"db:{row.id}",
        "db_id": row.id,
        "name": getattr(row, "template_name", "") or "",
        "template_type": getattr(row, "template_type", "") or "",
        "business_scope": business_scope,
        "category": category,
        "source": business_rules.get("source") or analyzed_data.get("source") or "db",
        "file_path": getattr(row, "original_file_path", None),
        "fields": fields if isinstance(fields, list) else [],
        "preview_data": preview_data,
    }


def _reused_reviewed_template(db, tenant_id: int, fingerprint: str) -> dict | None:
    """Oldest active reviewed-excel template with this cleaned layout, if the file exists."""
    from sqlalchemy import text

    from app.application.reviewed_excel_template_blocks import template_file_fingerprint

    rows = db.execute(
        text(
            """
            SELECT id, template_name, template_type, original_file_path, analyzed_data,
                   editable_config, business_rules, is_active
            FROM templates
            WHERE tenant_id = :tenant_id
              AND (is_active IS NULL OR is_active = 1)
            ORDER BY id
            """
        ),
        {"tenant_id": tenant_id},
    )
    for row in rows.yield_per(32):
        path = str(row.original_file_path or "")
        analyzed = _parse_json_dict(row.analyzed_data)
        preview = analyzed.get("preview_data")
        if not isinstance(preview, dict) or preview.get("reviewed_excel") is not True:
            continue
        if template_file_fingerprint(path, tenant_id=tenant_id) == fingerprint:
            result: dict = _build_template_payload_from_row(row)
            result["preview_data"] = {**result["preview_data"], "content_fingerprint": fingerprint}
            return result
    return None


def create_template_with_payload(payload: dict | None):
    return _create_template_with_payload_inner(payload or {})


def _create_template_with_payload_inner(payload: dict):
    try:
        import uuid
        from datetime import datetime

        from sqlalchemy import text

        from app.db.session import get_db

        _ensure_template_tables_ready()
        template_name = str(payload.get("name") or payload.get("template_name") or "").strip()
        if not template_name:
            return _j({"success": False, "message": "模板名称不能为空"}, 400)
        template_type = str(payload.get("template_type") or "Excel").strip()
        business_scope = str(
            payload.get("business_scope") or _infer_business_scope(template_type) or ""
        ).strip()
        raw_fields = payload.get("fields")
        fields = list(raw_fields) if isinstance(raw_fields, list) else []
        preview_data = (
            payload.get("preview_data") if isinstance(payload.get("preview_data"), dict) else {}
        )
        source = str(payload.get("source") or "generated").strip() or "generated"
        file_path = (
            str(payload.get("file_path") or payload.get("original_file_path") or "").strip() or None
        )
        if business_scope:
            valid, missing_terms = _validate_required_terms({}, fields, business_scope)
            if not valid:
                return _j(
                    {
                        "success": False,
                        "message": "必填字段未匹配，不能保存模板",
                        "business_scope": business_scope,
                        "missing_terms": missing_terms,
                    },
                    400,
                )
        incoming_category = str(payload.get("category") or "").strip().lower()
        if incoming_category not in ("excel", "word", "pptx", "pdf", "csv", "label"):
            incoming_category = "excel"
        analyzed_data = {
            "category": incoming_category,
            "source": source,
            "business_scope": business_scope,
            "fields": fields,
            "preview_data": preview_data,
        }
        editable_config = fields
        if not isinstance(preview_data, dict):
            preview_data = {}
        business_rules = {
            "business_scope": business_scope,
            "source": source,
            "selected_sheet_name": preview_data.get("selected_sheet_name")
            or preview_data.get("sheet_name")
            or "",
        }

        template_key = (
            f"TPL_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:8].upper()}"
        )
        from app.infrastructure.templates.tenant_scope import templates_tenant_id_for_insert
        from app.infrastructure.tenant_scope import TenantScopeError

        try:
            tenant_id = templates_tenant_id_for_insert()
        except TenantScopeError:
            return _j({"success": False, "message": "缺少租户上下文，无法创建模板"}, 403)

        reviewed = source == "reviewed_excel_cleanup" or preview_data.get("reviewed_excel") is True
        fingerprint = ""
        if reviewed and file_path:
            from app.application.reviewed_excel_template_blocks import (
                template_file_fingerprint,
            )

            fingerprint = template_file_fingerprint(file_path, tenant_id=tenant_id)
            preview_data = {
                key: value for key, value in preview_data.items() if key != "content_fingerprint"
            }
            if fingerprint:
                preview_data = {**preview_data, "content_fingerprint": fingerprint}
            analyzed_data["preview_data"] = preview_data

        with get_db() as db:
            if fingerprint and not preview_data.get("revision_parent"):
                reused = _reused_reviewed_template(db, tenant_id, fingerprint)
                if reused is not None:
                    record_template_mutation(db, reused["db_id"], "create")
                    return _j(
                        {
                            "success": True,
                            "message": "已有相同版式的模板，沿用那一份",
                            "reused": True,
                            "template": reused,
                        }
                    )
            # psycopg3 Cursor 无 lastrowid（PG 需 RETURNING）；SQLite 桌面端保持 lastrowid
            is_pg = db.get_bind().dialect.name == "postgresql"
            insert_sql = """
                    INSERT INTO templates (
                        template_key, template_name, template_type,
                        original_file_path, analyzed_data, editable_config,
                        zone_config, merged_cells_config, style_config,
                        business_rules, is_active, tenant_id
                    ) VALUES (
                        :template_key, :template_name, :template_type,
                        :original_file_path, :analyzed_data, :editable_config,
                        :zone_config, :merged_cells_config, :style_config,
                        :business_rules, :is_active, :tenant_id
                    )
                """ + (" RETURNING id" if is_pg else "")
            result = db.execute(
                text(insert_sql),
                {
                    "template_key": template_key,
                    "template_name": template_name,
                    "template_type": template_type,
                    "original_file_path": file_path,
                    "analyzed_data": json.dumps(analyzed_data, ensure_ascii=False),
                    "editable_config": json.dumps(editable_config, ensure_ascii=False),
                    "zone_config": json.dumps({}, ensure_ascii=False),
                    "merged_cells_config": json.dumps({}, ensure_ascii=False),
                    "style_config": json.dumps({}, ensure_ascii=False),
                    "business_rules": json.dumps(business_rules, ensure_ascii=False),
                    "is_active": 1,
                    "tenant_id": tenant_id,
                },
            )
            template_id = result.scalar_one() if is_pg else result.lastrowid
            record_template_mutation(db, template_id, "create")
            db.commit()
            try:
                db.execute(
                    text(
                        """
                        INSERT INTO template_usage_log (template_id, action, result)
                        VALUES (:template_id, 'create', :result)
                    """
                    ),
                    {"template_id": template_id, "result": f"创建模板：{template_name}"},
                )
                db.commit()
            except RECOVERABLE_ERRORS as e:
                logger.warning("记录模板创建日志失败: %s", e)

        return _j(
            {
                "success": True,
                "message": "模板创建成功",
                "template": {
                    "id": f"db:{template_id}",
                    "db_id": template_id,
                    "name": template_name,
                    "template_type": template_type,
                    "business_scope": business_scope,
                    "category": incoming_category,
                    "source": source,
                    "file_path": file_path,
                    "fields": fields,
                    "preview_data": preview_data,
                },
            }
        )
    except RECOVERABLE_ERRORS as e:
        return _j({"success": False, "message": f"创建失败：{str(e)}"}, 500)


def update_template_with_payload(payload: dict | None):
    """Compatibility entry; the application service owns the mutation."""
    from app.application.document_template_operations import update_template_with_payload as update

    return update(payload)
