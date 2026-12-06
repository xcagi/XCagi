from __future__ import annotations

import json
import logging
import os
import shutil
from datetime import datetime
from typing import Any, cast

from sqlalchemy import DateTime, bindparam, text

from app.db import session as db_session
from app.domain.template.ports import TemplateStorePort
from app.infrastructure.templates.stored_metadata import read_stored_template_metadata
from app.infrastructure.templates.template_discovery import (
    business_scope,
    discovery_directories,
    infer_template_type_from_filename,
    template_path_key,
    tenant_template_directories,
)
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.path_io.path_utils import get_app_data_dir

logger = logging.getLogger(__name__)


_TEMPLATE_MUTABLE_FIELDS = frozenset(
    {
        "template_name",
        "template_type",
        "original_file_path",
        "editable_config",
        "zone_config",
        "analyzed_data",
        "business_rules",
        "merged_cells_config",
        "style_config",
        "updated_at",
    }
)


def update_template_fields(db: Any, template_id: int, fields: dict[str, Any]) -> bool:
    """Update a visible template through the existing DAL, in the caller's transaction."""
    from app.infrastructure.templates.tenant_scope import templates_tenant_where_sql

    if not fields or not fields.keys() <= _TEMPLATE_MUTABLE_FIELDS:
        raise ValueError("invalid template update fields")
    tenant_sql, tenant_bind = templates_tenant_where_sql()
    assignments = ", ".join(column + " = :" + column for column in fields)
    if "updated_at" not in fields:
        assignments += ", updated_at = CURRENT_TIMESTAMP"
    statement = text(
        "UPDATE templates SET " + assignments + " WHERE id = :id AND (" + tenant_sql + ") RETURNING id"
    )
    if "updated_at" in fields:
        statement = statement.bindparams(bindparam("updated_at", type_=DateTime()))
    result = db.execute(statement, {"id": template_id, **fields, **tenant_bind})
    return result.fetchone() is not None


def append_template_update_log(db: Any, template_id: int) -> None:
    """Stage the existing usage receipt without opening or committing a transaction."""
    db.execute(
        text(
            "INSERT INTO template_usage_log (template_id, action, result) "
            "VALUES (:template_id, 'update', :result)"
        ),
        {"template_id": template_id, "result": "更新模板配置"},
    )


def iter_active_archive_template_rows(db: Any, tenant_id: int):
    """Stream the tenant's active archive rows in reuse priority order."""
    return db.execute(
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
    ).yield_per(32)


def insert_template_row(db: Any, values: dict[str, Any]) -> int:
    """Insert the supplied template fields and return the ID in the caller's transaction."""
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
    result = db.execute(text(insert_sql), values)
    return result.scalar_one() if is_pg else result.lastrowid


def append_archive_template_create_log(db: Any, template_id: int, template_name: str) -> None:
    db.execute(
        text(
            "INSERT INTO template_usage_log (template_id, action, result) "
            "VALUES (:template_id, 'create', :result)"
        ),
        {"template_id": template_id, "result": f"创建模板：{template_name}"},
    )


class FileSystemTemplateStore(TemplateStorePort):
    """
    模板库实现：
    - **主来源**: templates 表（表驱动，带 original_file_path / is_active 等）
    - **兼容来源**: 固定文件名（发货单模板.xlsx / 尹玉华132.xlsx），用于老模板与测试
    """

    def __init__(self, base_dir: str):
        self._base_dir = base_dir
        self._template_dir = os.path.join(base_dir, "templates")
        os.makedirs(self._template_dir, exist_ok=True)

    def _legacy_templates(self) -> list[dict]:
        common = [
            {"id": "shipment", "name": "发货单模板", "filename": "发货单模板.xlsx"},
            {"id": "fallback", "name": "备用模板", "filename": "尹玉华132.xlsx"},
        ]
        out: list[dict] = []
        for t in common:
            path1 = os.path.join(self._base_dir, t["filename"])
            path2 = os.path.join(self._template_dir, t["filename"])
            path = path1 if os.path.exists(path1) else (path2 if os.path.exists(path2) else None)
            out.append(
                {
                    "id": t["id"],
                    "name": t["name"],
                    "filename": t["filename"],
                    "exists": bool(path),
                    "path": path,
                    "file_path": path,
                    "template_type": "发货单",
                    "category": "excel",
                    "preview_capable": bool(path),
                    "is_active": 1,
                    "source": "legacy_fs",
                }
            )
        return out

    def _infer_template_type_from_filename(self, filename: str) -> str:
        return infer_template_type_from_filename(filename)

    @staticmethod
    def _business_scope(template_type: str | None) -> str | None:
        return business_scope(template_type)

    def _discovery_directories(self) -> list[str]:
        return discovery_directories(
            self._base_dir,
            self._template_dir,
            runtime_root=get_app_data_dir(),
        )

    def _discover_excel_templates(self) -> list[dict]:
        """从内置/租户私有目录自动发现 Excel 模板。"""
        candidates = self._discovery_directories()
        templates: list[dict] = []
        seen_paths = set()
        for folder in candidates:
            if not os.path.isdir(folder):
                continue
            try:
                for entry in os.listdir(folder):
                    lower = entry.lower()
                    if lower.startswith("~$"):
                        continue
                    if not (lower.endswith(".xlsx") or lower.endswith(".xls")):
                        continue
                    file_path = os.path.join(folder, entry)
                    if not os.path.isfile(file_path):
                        continue
                    norm_path = os.path.normcase(os.path.abspath(file_path))
                    if norm_path in seen_paths:
                        continue
                    seen_paths.add(norm_path)
                    template_type = self._infer_template_type_from_filename(entry)
                    templates.append(
                        {
                            "id": f"fs:{entry}",
                            "name": os.path.splitext(entry)[0],
                            "filename": entry,
                            "exists": True,
                            "path": file_path,
                            "file_path": file_path,
                            "template_type": template_type,
                            "category": self._map_category(template_type),
                            "business_scope": (
                                "orders"
                                if norm_path
                                == os.path.normcase(
                                    os.path.abspath(
                                        os.path.join(
                                            self._base_dir,
                                            "resources",
                                            "templates",
                                            "标准发货单.xlsx",
                                        )
                                    )
                                )
                                else self._business_scope(template_type)
                            ),
                            "preview_capable": True,
                            "is_active": 1,
                            "source": "fs_scan",
                        }
                    )
            except RECOVERABLE_ERRORS:
                continue
        return self._visible_scanned_templates(templates)

    def _discover_word_templates(self) -> list[dict]:
        """从与 Excel 相同的目录自动发现 Word 模板（.docx）。"""
        candidates = self._discovery_directories()
        templates: list[dict] = []
        seen_paths = set()
        for folder in candidates:
            if not os.path.isdir(folder):
                continue
            try:
                for entry in os.listdir(folder):
                    lower = entry.lower()
                    if lower.startswith("~$"):
                        continue
                    if not lower.endswith(".docx"):
                        continue
                    file_path = os.path.join(folder, entry)
                    if not os.path.isfile(file_path):
                        continue
                    norm_path = os.path.normcase(os.path.abspath(file_path))
                    if norm_path in seen_paths:
                        continue
                    seen_paths.add(norm_path)
                    base_name = os.path.splitext(entry)[0]
                    if lower == "price_list_default.docx":
                        base_name = "产品价格表（Word 价目）"
                    templates.append(
                        {
                            "id": f"fs:{entry}",
                            "name": base_name,
                            "filename": entry,
                            "exists": True,
                            "path": file_path,
                            "file_path": file_path,
                            "template_type": "Word",
                            "category": "word",
                            "preview_capable": True,
                            "is_active": 1,
                            "source": "fs_scan",
                        }
                    )
            except RECOVERABLE_ERRORS:
                continue
        return self._visible_scanned_templates(templates)

    def _visible_scanned_templates(self, templates: list[dict]) -> list[dict]:
        """Inactive owned assets must not reappear under an fs alias; keep bytes for references."""
        from app.infrastructure.tenant_scope import current_tenant_id

        runtime = get_app_data_dir()

        def key(path: str) -> str:
            return template_path_key(path, runtime_root=runtime)

        private_dirs = {key(folder) for folder in tenant_template_directories(runtime_root=runtime)}
        private_paths = {
            key(t["path"]) for t in templates if key(os.path.dirname(t["path"])) in private_dirs
        }
        if not private_paths:
            return templates
        try:
            with db_session.get_db() as db:
                with db.execute(
                    text(
                        "SELECT original_file_path FROM templates "
                        "WHERE tenant_id = :tenant_id AND is_active = 0 AND original_file_path IS NOT NULL"
                    ),
                    {"tenant_id": current_tenant_id()},
                    execution_options={"stream_results": True},
                ).yield_per(128) as inactive:
                    hidden = {
                        key(row[0]) for row in inactive if row[0] and key(row[0]) in private_paths
                    }
        except RECOVERABLE_ERRORS as exc:
            logger.warning("Template removal state unavailable: %s", exc)
            hidden = private_paths  # Fail closed rather than resurrecting removed private files.
        hidden |= {
            key(t["path"])
            for t in templates
            if key(t["path"]) in private_paths
            and os.path.normcase(os.path.realpath(t["path"]))
            != os.path.normcase(os.path.abspath(t["path"]))
        }
        hidden &= private_paths
        return [t for t in templates if key(t["path"]) not in hidden]

    @staticmethod
    def _map_category(template_type: str | None) -> str:
        t = (template_type or "").strip().lower()
        if any(k in t for k in ["标签", "label", "print", "打印"]):
            return "label_print"
        return "excel"

    def _db_templates(self) -> list[dict]:
        """从 templates 表读取模板元数据（按当前租户隔离；若表不存在则返回空列表）。"""
        from app.infrastructure.templates.tenant_scope import (
            ensure_templates_tenant_column,
            templates_tenant_where_sql,
        )

        ensure_templates_tenant_column()
        tenant_sql, tenant_bind = templates_tenant_where_sql()
        try:
            with db_session.get_db() as db:
                rows = db.execute(
                    text(
                        f"""
                        SELECT id, template_key, template_name, template_type,
                               original_file_path, is_active, tenant_id,
                               analyzed_data, editable_config, business_rules
                        FROM templates
                        WHERE (is_active IS NULL OR is_active = 1)
                          AND ({tenant_sql})
                        """
                    ),
                    tenant_bind,
                ).fetchall()
        except RECOVERABLE_ERRORS:
            return []

        out: list[dict] = []
        for r in rows:
            path = r.original_file_path if getattr(r, "original_file_path", None) else None
            exists = bool(path and os.path.exists(path))
            lower_fp = str(path or "").lower()
            category = (
                "word"
                if lower_fp.endswith((".docx", ".doc"))
                else self._map_category(getattr(r, "template_type", ""))
            )
            out.append(
                {
                    "id": f"db:{r.id}",
                    "db_id": r.id,
                    "template_key": getattr(r, "template_key", None),
                    "name": getattr(r, "template_name", ""),
                    "template_type": getattr(r, "template_type", ""),
                    "filename": os.path.basename(path) if path else None,
                    "exists": exists,
                    "path": path,
                    "file_path": path,
                    "category": category,
                    "business_scope": self._business_scope(getattr(r, "template_type", "")),
                    "preview_capable": exists,
                    "is_active": getattr(r, "is_active", 1),
                    "tenant_id": getattr(r, "tenant_id", None),
                    "source": "db",
                    **read_stored_template_metadata(r),
                }
            )
        return out

    def list_templates(self) -> list[dict]:
        # 自定义模板以数据库为准；固定 legacy 兼容项继续受租户隐藏规则控制。
        # 磁盘扫描仅用于导入候选与 id 解析，不能让已删除的数据库模板重新出现。
        templates = self._db_templates()
        templates.extend([t for t in self._legacy_templates() if t.get("exists")])

        # 按文件路径去重，避免 legacy 与数据库记录重复展示
        deduped: list[dict] = []
        seen = set()
        for tpl in templates:
            path = str(tpl.get("path") or "").strip()
            key = os.path.normcase(os.path.abspath(path)) if path else str(tpl.get("id") or "")
            if key in seen:
                continue
            seen.add(key)
            deduped.append(tpl)
        return self._without_hidden_paths(deduped)

    @staticmethod
    def _without_hidden_paths(templates: list[dict]) -> list[dict]:
        """内置/安装资源支持按租户隐藏，避免「清理后仍显示」。"""
        from app.infrastructure.templates.template_preferences import hidden_template_paths

        hidden = hidden_template_paths()
        if not hidden:
            return templates
        runtime = get_app_data_dir()
        hidden_keys = {template_path_key(path, runtime_root=runtime) for path in hidden}
        kept: list[dict] = []
        for tpl in templates:
            path = str(tpl.get("path") or "").strip()
            if path and template_path_key(path, runtime_root=runtime) in hidden_keys:
                continue
            kept.append(tpl)
        return kept

    def list_by_type(self, template_type: str, active_only: bool = True) -> list[dict]:
        db_templates = [t for t in self._db_templates() if t.get("template_type") == template_type]
        if active_only:
            db_templates = [t for t in db_templates if t.get("is_active", 1)]
        return db_templates

    def get_default_for_type(self, template_type: str) -> dict | None:
        # 1) 优先从 DB 中选出 active 且文件存在的模板，按 db_id 倒排取一个
        candidates = [
            t
            for t in self._db_templates()
            if t.get("template_type") == template_type
            and t.get("is_active", 1)
            and t.get("path")
            and os.path.exists(t["path"])
        ]
        if candidates:
            candidates.sort(key=lambda x: x.get("db_id", 0), reverse=True)
            return candidates[0]

        # 2) DB 没有可用模板时，回退到 legacy 发货单模板
        if template_type == "发货单":
            for t in self._legacy_templates():
                if t["id"] == "shipment" and t.get("path"):
                    return t

        return None

    def resolve_template_file(self, template_id: str) -> str | None:
        # 1) 支持 "db:<id>" 形式（表驱动）
        if template_id.startswith("db:"):
            try:
                db_id = int(template_id.split(":", 1)[1])
            except ValueError:
                db_id = None
            if db_id is not None:
                try:
                    from app.infrastructure.templates.tenant_scope import templates_tenant_where_sql

                    tenant_sql, tenant_bind = templates_tenant_where_sql()
                    with db_session.get_db() as db:
                        row = db.execute(
                            text(
                                "SELECT original_file_path FROM templates "
                                f"WHERE id = :id AND ({tenant_sql}) AND (is_active IS NULL OR is_active = 1)"
                            ),
                            {"id": db_id, **tenant_bind},
                        ).fetchone()
                    if row and row.original_file_path and os.path.exists(row.original_file_path):
                        return cast("str | None", row.original_file_path)
                except RECOVERABLE_ERRORS:
                    pass

        # 1.5) 支持 "fs:<filename>" 形式（文件扫描来源）
        if template_id.startswith("fs:"):
            # Resolve only IDs advertised by the server's visible catalog.
            # Request strings never become filesystem path components.
            for row in self._discover_excel_templates() + self._discover_word_templates():
                if row["id"] == template_id:
                    return cast("str | None", row.get("path"))
            return None

        # 2) 模板文件路由目前仍使用 "shipment"/"fallback" 这种字符串 ID，继续走 legacy 逻辑
        templates = self._legacy_templates()
        t = next((x for x in templates if x["id"] == template_id), None)
        if not t:
            return None
        return t.get("path")

    def save_template_file(self, source_name: str, target_name: str, overwrite: bool) -> dict:
        source_name = (source_name or "").strip() or "尹玉华132.xlsx"
        target_name = (target_name or "").strip() or "发货单模板.xlsx"

        source_path = os.path.join(self._base_dir, source_name)
        if not os.path.exists(source_path):
            alt = os.path.join(self._template_dir, source_name)
            source_path = alt if os.path.exists(alt) else source_path

        target_path = os.path.join(self._base_dir, target_name)

        if not os.path.exists(source_path):
            return {"success": False, "message": f"源模板不存在: {source_name}"}

        if os.path.exists(target_path) and not overwrite:
            return {
                "success": True,
                "message": "目标模板已存在，未覆盖",
                "saved": False,
                "template_name": target_name,
                "template_path": target_path,
            }

        # 复制文件（注意：测试中会对 shutil.copy2 与 os.path.exists 做 Mock，这里保持不变即可）
        shutil.copy2(source_path, target_path)

        # 记录 / 更新 templates 表（表驱动）——失败不影响返回
        from app.infrastructure.tenant_scope import TenantScopeError

        try:
            from sqlalchemy import text as sql_text

            from app.infrastructure.templates.tenant_scope import (
                templates_tenant_id_for_insert,
                templates_tenant_where_sql,
            )

            tenant_id = templates_tenant_id_for_insert()
            tenant_sql, tenant_bind = templates_tenant_where_sql()
            with db_session.get_db() as db:
                # 这里不强制唯一约束，只是简单插入一条记录，并将同类型旧记录标记为非激活
                db.execute(
                    sql_text(
                        f"""
                        UPDATE templates
                        SET is_active = 0, updated_at = :updated_at
                        WHERE template_type = :template_type AND ({tenant_sql})
                        """
                    ).bindparams(bindparam("updated_at", type_=DateTime())),
                    {
                        "template_type": "发货单",
                        "updated_at": datetime.now(),
                        **tenant_bind,
                    },
                )
                insert_template_row(
                    db,
                    {
                        "template_key": f"FS_{target_name}",
                        "template_name": "发货单模板",
                        "template_type": "发货单",
                        "original_file_path": target_path,
                        "analyzed_data": "{}",
                        "editable_config": "{}",
                        "zone_config": "{}",
                        "merged_cells_config": "{}",
                        "style_config": "{}",
                        "business_rules": "{}",
                        "is_active": 1,
                        "tenant_id": tenant_id,
                    },
                )
                db.commit()
        except RECOVERABLE_ERRORS:
            pass
        except TenantScopeError:
            # 缺租户时忽略 DB 元数据写入，仍保持文件模式可用
            pass

        return {
            "success": True,
            "message": "模板保存成功",
            "saved": True,
            "template_name": target_name,
            "template_path": target_path,
        }

    def update_template(self, template_id: int, template_data: dict[str, Any]) -> dict[str, Any]:
        """更新模板元数据（当前只支持改名，用于把机器占位名换成业务名）。"""
        name = str(template_data.get("template_name") or template_data.get("name") or "").strip()
        if not name:
            return {"success": False, "message": "模板名称不能为空"}
        try:
            with db_session.get_db() as db:
                updated = update_template_fields(db, int(template_id), {"template_name": name})
                db.commit()
            if not updated:
                return {"success": False, "message": "模板不存在或不属于当前租户"}
            return {"success": True, "message": "模板已更新", "id": int(template_id)}
        except RECOVERABLE_ERRORS as e:
            logger.error("update_template failed: %s", e, exc_info=True)
            return {"success": False, "message": str(e)}

    def save_template(self, template_data: dict[str, Any]) -> dict[str, Any]:
        """将模板元数据写入 templates 表（供 POST /api/excel/templates 等使用）。"""
        name = (template_data.get("template_name") or "").strip()
        if not name:
            return {"success": False, "message": "模板名称不能为空"}

        def _dumps(obj: Any) -> str | None:
            if obj is None:
                return None
            return json.dumps(obj, ensure_ascii=False)

        template_type = template_data.get("template_type") or "Excel"
        template_key = (template_data.get("template_key") or f"tpl_{name}").strip()
        original_file_path = template_data.get("original_file_path") or ""

        try:
            from app.infrastructure.templates.tenant_scope import templates_tenant_id_for_insert
            from app.infrastructure.tenant_scope import TenantScopeError

            tenant_id = templates_tenant_id_for_insert()
            with db_session.get_db() as db:
                res = db.execute(
                    text(
                        """
                        INSERT INTO templates (
                            template_key, template_name, template_type, original_file_path,
                            analyzed_data, editable_config, zone_config, merged_cells_config,
                            style_config, business_rules, is_active, tenant_id,
                            created_at, updated_at
                        ) VALUES (
                            :template_key, :template_name, :template_type, :original_file_path,
                            :analyzed_data, :editable_config, :zone_config, :merged_cells_config,
                            :style_config, :business_rules, 1, :tenant_id,
                            CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                        )
                        """
                    ),
                    {
                        "template_key": template_key,
                        "template_name": name,
                        "template_type": template_type,
                        "original_file_path": original_file_path or None,
                        "analyzed_data": _dumps(template_data.get("analyzed_data")),
                        "editable_config": _dumps(template_data.get("editable_config")),
                        "zone_config": _dumps(template_data.get("zone_config")),
                        "merged_cells_config": _dumps(template_data.get("merged_cells_config")),
                        "style_config": _dumps(template_data.get("style_config")),
                        "business_rules": _dumps(template_data.get("business_rules")),
                        "tenant_id": tenant_id,
                    },
                )
                db.commit()
                new_id = getattr(res, "lastrowid", None)
            return {"success": True, "message": "模板创建成功", "id": new_id}
        except TenantScopeError:
            return {"success": False, "message": "缺少租户上下文，无法创建模板"}
        except RECOVERABLE_ERRORS as e:
            logger.error("save_template failed: %s", e, exc_info=True)
            return {"success": False, "message": str(e)}
