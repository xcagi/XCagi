"""Document-template operations shared by HTTP, Agent tools and office ingest."""

from __future__ import annotations

import json
import logging
import os
import shutil
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any, BinaryIO

from app.application.template_mutation_receipt import record_template_mutation
from app.domain.shared_services import document_templates as _tpl
from app.infrastructure.templates.template_discovery import template_path_key
from app.infrastructure.tenant_scope import current_tenant_id, owned_tenant_id
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.path_io.path_utils import get_app_data_dir, get_base_dir

logger = logging.getLogger(__name__)


class _UploadLikeFile:
    """最小化的上传文件封装，仅实现 ``filename`` 与 ``save(path)``。

    旨在替换历史上的 ``werkzeug.datastructures.FileStorage``，给
    ``document_templates_service.analyze_template_with_upload`` 使用。
    """

    def __init__(
        self, stream: BinaryIO, filename: str, content_type: str = "application/octet-stream"
    ) -> None:
        self.stream = stream
        self.filename = filename
        self.content_type = content_type
        tenant = owned_tenant_id()
        self._owned_root = Path(get_app_data_dir()).resolve() if tenant is not None else None
        self.upload_directory = (
            str(self._owned_root / "tenants" / str(tenant) / "document_templates")
            if self._owned_root is not None
            else ""
        )

    def save(self, dst: str) -> None:
        self.stream.seek(0)
        if self._owned_root is not None:
            from app.application.shipment_excel_elt_security import _open_elt_output_under_root

            path = Path(dst)
            if path.parent != Path(self.upload_directory):
                raise ValueError(
                    "template upload must remain in its authenticated tenant directory"
                )
            with _open_elt_output_under_root(path, self._owned_root) as output:
                shutil.copyfileobj(self.stream, output)
            return
        with open(dst, "wb") as fp:
            shutil.copyfileobj(self.stream, fp)


def _unpack_response(raw: Any) -> tuple[dict, int]:
    if isinstance(raw, tuple):
        resp = raw[0]
        code = int(raw[1]) if len(raw) > 1 else 200
    else:
        resp = raw
        code = int(getattr(resp, "status_code", 200) or 200)

    # 鸭子类型：app.http.json_response 返回的 Response 子类暴露了 get_json。
    get_json = getattr(resp, "get_json", None)
    if callable(get_json):
        data = get_json(silent=True)
        if isinstance(data, dict):
            return data, code
    return {"success": False, "message": "invalid templates response"}, 500


@contextmanager
def _optional_archive_usage_log(db, action: str):
    """The archive mutation is already committed when its optional usage log begins."""
    from sqlalchemy.exc import ProgrammingError

    try:
        yield
        db.commit()
    except (*RECOVERABLE_ERRORS, ProgrammingError) as e:
        # Psycopg identifies a missing table with SQLSTATE undefined_table.
        if isinstance(e, ProgrammingError) and getattr(e.orig, "sqlstate", None) != "42P01":
            raise
        db.rollback()
        logger.warning("记录模板%s日志失败: %s", action, e)


def _reused_reviewed_template(db, tenant_id: int, fingerprint: str) -> dict | None:
    """Oldest active reviewed-excel template with this cleaned layout, if the file exists."""
    from app.application.reviewed_excel_template_blocks import template_file_fingerprint
    from app.domain.shared_services.document_templates import crud as _crud
    from app.infrastructure.templates.template_store_impl import iter_active_archive_template_rows

    for row in iter_active_archive_template_rows(db, tenant_id):
        path = str(row.original_file_path or "")
        analyzed = _crud._parse_json_dict(row.analyzed_data)
        preview = analyzed.get("preview_data")
        if not isinstance(preview, dict) or preview.get("reviewed_excel") is not True:
            continue
        if template_file_fingerprint(path, tenant_id=tenant_id) == fingerprint:
            result: dict = _crud._build_template_payload_from_row(row)
            result["preview_data"] = {**result["preview_data"], "content_fingerprint": fingerprint}
            return result
    return None


def create_template_with_payload(payload: dict | None):
    """Create or reuse an archived template in the authenticated tenant."""
    from app.domain.shared_services.document_templates import crud as _crud

    payload = payload or {}
    try:
        import uuid
        from datetime import datetime

        from app.db.session import get_db
        from app.infrastructure.templates.template_store_impl import (
            append_archive_template_create_log,
            insert_template_row,
        )

        _crud._ensure_template_tables_ready()
        template_name = str(payload.get("name") or payload.get("template_name") or "").strip()
        if not template_name:
            return _crud._j({"success": False, "message": "模板名称不能为空"}, 400)
        template_type = str(payload.get("template_type") or "Excel").strip()
        business_scope = str(
            payload.get("business_scope") or _crud._infer_business_scope(template_type) or ""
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
            valid, missing_terms = _crud._validate_required_terms({}, fields, business_scope)
            if not valid:
                return _crud._j(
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
            return _crud._j({"success": False, "message": "缺少租户上下文，无法创建模板"}, 403)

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
                    return _crud._j(
                        {
                            "success": True,
                            "message": "已有相同版式的模板，沿用那一份",
                            "reused": True,
                            "template": reused,
                        }
                    )
            template_id = insert_template_row(
                db,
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
            record_template_mutation(db, template_id, "create")
            db.commit()
            with _optional_archive_usage_log(db, "创建"):
                append_archive_template_create_log(db, template_id, template_name)

        return _crud._j(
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
        return _crud._j({"success": False, "message": f"创建失败：{str(e)}"}, 500)


def run_archive_template_create(payload: dict | None) -> tuple[dict, int]:
    return _unpack_response(create_template_with_payload(payload or {}))


def update_template_with_payload(payload: dict | None):
    """Apply document-template updates at the existing application boundary."""
    return _update_template_with_payload_inner(payload or {})


def _update_template_with_payload_inner(payload: dict):
    from app.domain.shared_services.document_templates import crud as _crud

    try:
        from datetime import datetime

        from sqlalchemy import text

        from app.db.session import get_db
        from app.infrastructure.templates.template_store_impl import (
            append_template_update_log,
            update_template_fields,
        )

        _crud._ensure_template_tables_ready()
        db_id = _crud._normalize_db_template_id(payload.get("id"))
        if db_id is None:
            return _crud._j({"success": False, "message": "模板 id 无效"}, 400)
        from app.infrastructure.templates.tenant_scope import templates_tenant_where_sql

        tenant_sql, tenant_bind = templates_tenant_where_sql()
        with get_db() as db:
            row = db.execute(
                text(
                    f"""
                    SELECT id, template_name, template_type, original_file_path,
                           analyzed_data, editable_config, business_rules
                    FROM templates
                    WHERE id = :id AND ({tenant_sql})
                """
                ),
                {"id": db_id, **tenant_bind},
            ).fetchone()
            if not row:
                return _crud._j({"success": False, "message": "模板不存在"}, 404)
            existing_analyzed_data = _crud._parse_json_dict(getattr(row, "analyzed_data", None))
            existing_business_rules = _crud._parse_json_dict(getattr(row, "business_rules", None))
            existing_scope = str(
                existing_business_rules.get("business_scope")
                or existing_analyzed_data.get("business_scope")
                or _crud._infer_business_scope(getattr(row, "template_type", ""))
                or ""
            ).strip()

            incoming_template_type = str(
                payload.get("template_type") or getattr(row, "template_type", "") or ""
            ).strip()
            incoming_scope = str(
                payload.get("business_scope")
                or existing_scope
                or _crud._infer_business_scope(incoming_template_type)
                or ""
            ).strip()
            enforce_scope_match = bool(
                payload.get("enforce_scope_match") or payload.get("replace_mode")
            )
            if (
                enforce_scope_match
                and existing_scope
                and incoming_scope
                and existing_scope != incoming_scope
            ):
                return _crud._j(
                    {
                        "success": False,
                        "message": f"仅允许替换同业务范围模板：当前为 {existing_scope}，目标为 {incoming_scope}",
                    },
                    400,
                )
            params = {"updated_at": datetime.now()}

            new_name = str(payload.get("name") or payload.get("template_name") or "").strip()
            if new_name:
                params["template_name"] = new_name

            if incoming_template_type:
                params["template_type"] = incoming_template_type

            file_path = str(
                payload.get("file_path") or payload.get("original_file_path") or ""
            ).strip()
            if file_path:
                params["original_file_path"] = file_path

            incoming_fields = payload.get("fields")
            incoming_preview_data = payload.get("preview_data")
            source = str(
                payload.get("source")
                or existing_business_rules.get("source")
                or existing_analyzed_data.get("source")
                or "db"
            ).strip()
            fields_for_validation = (
                incoming_fields
                if isinstance(incoming_fields, list)
                else (
                    existing_analyzed_data.get("fields")
                    if isinstance(existing_analyzed_data.get("fields"), list)
                    else []
                )
            )
            if incoming_scope:
                valid, missing_terms = _crud._validate_required_terms(
                    {}, fields_for_validation, incoming_scope
                )
                if not valid:
                    return _crud._j(
                        {
                            "success": False,
                            "message": "必填字段未匹配，不能替换模板",
                            "business_scope": incoming_scope,
                            "missing_terms": missing_terms,
                        },
                        400,
                    )
            new_analyzed_data = {
                **existing_analyzed_data,
                "source": source,
                "business_scope": incoming_scope,
            }
            incoming_category = str(payload.get("category") or "").strip().lower()
            if incoming_category in ("excel", "word"):
                new_analyzed_data["category"] = incoming_category
            if isinstance(incoming_fields, list):
                new_analyzed_data["fields"] = incoming_fields
                params["editable_config"] = json.dumps(incoming_fields, ensure_ascii=False)
            if isinstance(incoming_preview_data, dict):
                merged_preview = {
                    **(
                        existing_analyzed_data.get("preview_data")
                        if isinstance(existing_analyzed_data.get("preview_data"), dict)
                        else {}
                    ),
                    **incoming_preview_data,
                }
                new_analyzed_data["preview_data"] = merged_preview

            if file_path:
                preview = new_analyzed_data.get("preview_data")
                if isinstance(preview, dict):
                    new_analyzed_data["preview_data"] = {
                        key: value for key, value in preview.items() if key != "content_fingerprint"
                    }

            params["analyzed_data"] = json.dumps(new_analyzed_data, ensure_ascii=False)

            new_business_rules = {
                **existing_business_rules,
                "business_scope": incoming_scope,
                "source": source,
            }
            if isinstance(incoming_preview_data, dict):
                selected_sheet_name = incoming_preview_data.get(
                    "selected_sheet_name"
                ) or incoming_preview_data.get("sheet_name")
                if selected_sheet_name:
                    new_business_rules["selected_sheet_name"] = selected_sheet_name
            params["business_rules"] = json.dumps(new_business_rules, ensure_ascii=False)

            if not update_template_fields(db, db_id, params):
                return _crud._j({"success": False, "message": "模板不存在"}, 404)
            record_template_mutation(db, db_id, "update")
            db.commit()

            with _optional_archive_usage_log(db, "更新"):
                append_template_update_log(db, db_id)

            refreshed = db.execute(
                text(
                    f"""
                    SELECT id, template_name, template_type, original_file_path,
                           analyzed_data, business_rules
                    FROM templates
                    WHERE id = :id AND ({tenant_sql})
                """
                ),
                {"id": db_id, **tenant_bind},
            ).fetchone()

        return _crud._j(
            {
                "success": True,
                "message": "模板更新成功",
                "template": _crud._build_template_payload_from_row(refreshed),
            }
        )
    except RECOVERABLE_ERRORS as e:
        return _crud._j({"success": False, "message": f"更新失败：{str(e)}"}, 500)


def run_archive_template_update(payload: dict | None) -> tuple[dict, int]:
    return _unpack_response(update_template_with_payload(payload or {}))


def deactivate_template_row(template_id: int, *, allow_unassigned: bool, log_usage: bool) -> bool:
    """Deactivate one visible row and stage its audit records in the same transaction."""
    from sqlalchemy import DateTime, bindparam, text

    from app.db.session import get_db
    from app.infrastructure.templates.tenant_scope import templates_tenant_where_sql

    tenant_sql, tenant_bind = templates_tenant_where_sql(allow_legacy_null=allow_unassigned)
    statement = text(
        "UPDATE templates SET is_active = 0, updated_at = :updated_at "
        f"WHERE id = :id AND ({tenant_sql}) AND (is_active IS NULL OR is_active <> 0) RETURNING id"
    ).bindparams(bindparam("updated_at", type_=DateTime()))
    with get_db() as db:
        row = db.execute(
            statement,
            {
                "id": template_id,
                **tenant_bind,
                "updated_at": datetime.now(),
            },
        ).fetchone()
        if row is None:
            # A concurrent or repeated delete must not rewrite the original audit or timestamp.
            inactive = db.execute(
                text(
                    f"SELECT id FROM templates WHERE id = :id AND ({tenant_sql}) AND is_active = 0"
                ),
                {"id": template_id, **tenant_bind},
            ).fetchone()
            return inactive is not None
        if log_usage:
            db.execute(
                text(
                    "INSERT INTO template_usage_log (template_id, action, result) "
                    "VALUES (:id, 'delete', :message)"
                ),
                {"id": template_id, "message": "删除模板"},
            )
        record_template_mutation(db, template_id, "delete")
        db.commit()
    return True


def run_archive_template_delete(
    payload: dict | None, *, base_dir: str | None = None
) -> tuple[dict, int]:
    data = dict(payload or {})
    raw_id = str(data.get("id") or "")
    template_id = raw_id if raw_id.startswith("fs:") else raw_id.strip()
    if not template_id:
        return {"success": False, "message": "缺少模板 id"}, 400
    tenant_id = current_tenant_id()
    if tenant_id is None:
        return {"success": False, "message": "缺少租户上下文，无法删除模板"}, 403

    if template_id.startswith("fs:"):
        raw_filename = template_id.split(":", 1)[1]
        if not raw_filename:
            return {"success": False, "message": "模板文件名无效"}, 400

        filename = os.path.basename(raw_filename)
        if (
            not filename
            or filename in (".", "..")
            or filename != raw_filename
            or os.path.isabs(raw_filename)
            or "/" in raw_filename
            or "\\" in raw_filename
            or ":" in raw_filename
            or "\0" in raw_filename
            or os.path.splitext(raw_filename)[1].lower() not in {".xlsx", ".xls", ".docx"}
            or os.sep in raw_filename
            or (os.altsep and os.altsep in raw_filename)
        ):
            return {"success": False, "message": "模板文件名无效"}, 400

        root = str(base_dir or get_base_dir())
        # fs IDs contain only a filename: a built-in collision cannot identify
        # a tenant file unambiguously. Never mutate installation resources.
        if any(
            os.path.lexists(os.path.join(folder, filename))
            for folder in (
                root,
                os.path.join(root, "templates"),
                os.path.join(root, "resources", "templates"),
            )
        ):
            return {"success": False, "message": "内置模板不可删除，请先另存为自定义模板"}, 403
        runtime_root = get_app_data_dir()
        runtime = os.path.realpath(runtime_root)
        tenant_root = os.path.join(runtime, "tenants", str(tenant_id))
        candidates = []
        for folder in ("templates", "document_templates"):
            path = os.path.join(tenant_root, folder, filename)
            if os.path.normcase(os.path.realpath(path)) != os.path.normcase(os.path.abspath(path)):
                return {"success": False, "message": "模板路径包含符号链接，无法删除"}, 403
            if os.path.isfile(path):
                candidates.append(path)
        if not candidates:
            return {"success": False, "message": f"模板文件不存在: {filename}"}, 404
        from sqlalchemy import text

        from app.db.init_db import init_template_tables
        from app.db.session import get_db
        from app.infrastructure.templates.tenant_scope import ensure_templates_tenant_column

        # Never mutate filesystem bytes. Persist a reversible inactive asset in
        # the existing table: concurrent references/path replacements stay safe.
        try:
            init_template_tables()
            ensure_templates_tenant_column()
            with get_db() as db:

                def file_key(path):
                    return os.path.normcase(os.path.realpath(path))

                states: list[dict[str, Any]] = []
                for path in candidates:
                    identity = template_path_key(path, runtime_root=runtime_root)
                    states.append(
                        {
                            "path": path,
                            "identity": identity,
                            "physical": file_key(path),
                            "key": f"removed_fs_{tenant_id}_{sha256(identity.encode('utf-8')).hexdigest()}",
                            "inactive": False,
                            "marker_id": None,
                            "referenced": False,
                        }
                    )
                # Historical references may use path aliases. Stream all of them
                # but retain only the two possible assets' aggregate state.
                with db.execute(
                    text(
                        "SELECT id, tenant_id, template_key, original_file_path, is_active FROM templates "
                        "WHERE original_file_path IS NOT NULL"
                    ),
                    execution_options={"stream_results": True},
                ).yield_per(128) as rows:
                    for row in rows:
                        if not row.original_file_path or "\0" in row.original_file_path:
                            continue  # Unrepresentable paths cannot reference a filesystem asset.
                        identity = template_path_key(
                            row.original_file_path, runtime_root=runtime_root
                        )
                        physical = file_key(row.original_file_path)
                        owned_inactive = row.tenant_id == tenant_id and row.is_active == 0
                        for state in states:
                            if identity == state["identity"] and owned_inactive:
                                state["inactive"] = True
                            if identity == state["identity"] or physical == state["physical"]:
                                if owned_inactive and row.template_key == state["key"]:
                                    state["marker_id"] = row.id
                                else:
                                    state["referenced"] = True
                visible = [state for state in states if not state["inactive"]]
                if not visible and len(states) > 1:
                    if all(
                        state["marker_id"] is not None and not state["referenced"]
                        for state in states
                    ):
                        return {
                            "success": True,
                            "message": "模板已移除",
                            "deleted": {
                                "id": template_id,
                                "soft_deleted": True,
                                "already_removed": True,
                            },
                        }, 200
                targets = visible or states
                if len(targets) != 1:
                    return {"success": False, "message": "存在同名模板，无法确定删除目标"}, 409
                state = targets[0]
                target_path, marker_key, marker_id = state["path"], state["key"], state["marker_id"]
                if state["referenced"]:
                    return {
                        "success": False,
                        "message": "模板文件仍被引用，请通过已保存模板移除",
                    }, 409
                if marker_id is None:
                    result = db.execute(
                        text(
                            "INSERT INTO templates (template_key, template_name, template_type, "
                            "original_file_path, is_active, tenant_id) "
                            "VALUES (:key, :name, :type, :path, 0, :tenant_id) RETURNING id"
                        ),
                        {
                            "key": marker_key,
                            "name": os.path.splitext(filename)[0],
                            "type": "Word" if filename.lower().endswith(".docx") else "Excel",
                            "path": target_path,
                            "tenant_id": tenant_id,
                        },
                    )
                    marker_id = result.scalar_one()
                record_template_mutation(db, marker_id, "delete")
                db.commit()
        except RECOVERABLE_ERRORS:
            return {"success": False, "message": "无法安全删除模板，请稍后重试"}, 503
        return {
            "success": True,
            "message": "模板删除成功",
            "deleted": {
                "id": template_id,
                "path": target_path,
                "db_id": marker_id,
                "soft_deleted": True,
            },
        }, 200

    db_id = None
    if template_id.startswith("db:"):
        raw_db_id = template_id.split(":", 1)[1].strip()
        if raw_db_id.isdigit():
            db_id = int(raw_db_id)
    elif template_id.isdigit():
        db_id = int(template_id)
    if db_id is not None:
        from app.db.init_db import init_template_tables
        from app.infrastructure.templates.tenant_scope import ensure_templates_tenant_column

        try:
            init_template_tables()
            ensure_templates_tenant_column()
        except RECOVERABLE_ERRORS:
            pass
        if not deactivate_template_row(db_id, allow_unassigned=False, log_usage=False):
            return {"success": False, "message": "模板不存在"}, 404
        return {
            "success": True,
            "message": "模板删除成功",
            "deleted": {"id": template_id, "db_id": db_id, "soft_deleted": True},
        }, 200

    return {"success": False, "message": f"暂不支持删除该模板类型: {template_id}"}, 400


def run_archive_template_analyze(
    *,
    file_body: bytes,
    filename: str,
    template_name: str = "",
    template_scope: str = "",
) -> tuple[dict, int]:
    fs = _UploadLikeFile(
        stream=BytesIO(file_body),
        filename=filename,
        content_type="application/octet-stream",
    )
    return _unpack_response(_tpl.analyze_template_with_upload(fs, template_name, template_scope))
