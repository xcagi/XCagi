from __future__ import annotations

import logging

from app.domain.shared_services.document_templates.renderer import (
    _parse_json_dict,
    _parse_json_list,
)
from app.domain.shared_services.document_templates.variables import (
    _infer_business_scope,
)
from app.domain.shared_services.document_templates.variables import (
    _validate_required_terms as _validate_required_terms,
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


def create_template_with_payload(payload: dict | None):
    """Compatibility entry for the archive template application service."""
    from app.application.document_template_operations import create_template_with_payload as create

    return create(payload)


def update_template_with_payload(payload: dict | None):
    """Compatibility entry; the application service owns the mutation."""
    from app.application.document_template_operations import update_template_with_payload as update

    return update(payload)
