"""Background preview creation, mapping, validation, and row materialisation."""

from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy.orm import Session

from app.application.elt.compatibility_presets import validate_compatibility_preset
from app.application.elt.errors import EltError
from app.application.elt.mapping_assist import (
    enhance_mappings_with_llm as enhance_mappings_with_llm,
)
from app.application.elt.parsers import (
    KNOWLEDGE_ONLY_SUFFIXES,
    ParsedDataset,
)
from app.application.elt.parsers import (
    parse_file as parse_file,
)
from app.application.elt.service_preview_helpers import (
    row_context,
    suggest_mappings,
    update_linked_companion_summary,
)
from app.application.elt.service_preview_worker import PreviewWorkerMixin
from app.application.elt.service_source import SourceServiceMixin
from app.application.elt.service_support import (
    ELT_SHIPMENT_DOCUMENT_TEMPLATE_DESCRIPTION,
    dump_json,
    load_json,
    new_id,
)
from app.application.elt.service_support import (
    EXECUTOR as EXECUTOR,
)
from app.application.elt.service_support import (
    SUBMITTED as SUBMITTED,
)
from app.application.elt.service_support import (
    SUBMITTED_LOCK as SUBMITTED_LOCK,
)
from app.application.elt.service_support import (
    new_session as new_session,
)
from app.application.elt.targets import TargetAdapter, get_adapter
from app.db.models.elt import EltRun, EltUpload
from app.infrastructure.tenant_scope import tenant_id_for_write
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)


class PreviewServiceMixin(SourceServiceMixin, PreviewWorkerMixin):
    if TYPE_CHECKING:
        _adviser: Any
        _current_version: Any
        _owned_run: Any
        _owned_template: Any
        _owned_upload: Any
        get_run: Any

    def create_preview(
        self,
        db: Session,
        *,
        owner_user_id: int,
        upload_id: str,
        target_type: str,
        template_id: str | None = None,
        compatibility_preset_id: str | None = None,
        target_config_id: str | None = None,
        source_dataset: ParsedDataset | None = None,
        dynamic_schema: dict[str, Any] | None = None,
        checkpoint_run_id: str | None = None,
    ) -> dict[str, Any]:
        upload = self._owned_upload(db, upload_id, owner_user_id)
        target_detection: dict[str, Any] | None = None
        if str(target_type or "").strip().lower() == "auto":
            from app.application.elt.target_detection import detect_elt_target

            target_detection = detect_elt_target(
                upload.storage_path,
                suffix=upload.suffix,
                owner_user_id=upload.owner_user_id,
            )
            target_type = str(target_detection["target_type"])
        adapter = get_adapter(target_type)
        if upload.suffix in KNOWLEDGE_ONLY_SUFFIXES and adapter.type != "knowledge":
            raise EltError(
                "ELT_KNOWLEDGE_ONLY_FILE",
                "Word/PPT 仅可进入知识库",
            )
        template = None
        version = None
        draft: dict[str, Any] = {
            "field_mappings": [],
            "validation_rules": [],
            "match_keys": list(adapter.default_match_keys),
            "allowed_update_fields": [],
            "action_rules": {"duplicate": "skip"},
            "target_config_id": target_config_id,
            "ocr_confirmed": False,
        }
        if adapter.type == "attendance":
            from app.application.elt.attendance_target_store import TARGET_KEY, capture_target

            draft[TARGET_KEY] = capture_target(
                db, tenant_id=upload.tenant_id, owner_user_id=owner_user_id
            )
        # 模型推断出的通用表结构随预演草稿保存，执行时据此复用同一张动态表。
        inferred_schema = (
            target_detection.get("dynamic_schema") if isinstance(target_detection, dict) else None
        )
        if isinstance(inferred_schema, dict) and inferred_schema:
            draft["dynamic_schema"] = inferred_schema
        elif isinstance(dynamic_schema, dict) and dynamic_schema:
            draft["dynamic_schema"] = dynamic_schema
        elif target_type == "dynamic_table" and source_dataset is not None:
            # 没有模型推断时至少按表头建表，保证数据有确定落点而不是报错。
            draft["dynamic_schema"] = {
                "table_name": "",
                "columns": [],
                "dedupe_keys": [],
                "headers": list(source_dataset.headers),
            }
        requested_preset_id = str(compatibility_preset_id or "").strip()
        if template_id:
            template = self._owned_template(db, template_id, owner_user_id)
            if template.description == ELT_SHIPMENT_DOCUMENT_TEMPLATE_DESCRIPTION:
                raise EltError(
                    "ELT_SHIPMENT_TEMPLATE_NOT_IMPORT_TEMPLATE",
                    "发货单版式仅用于开单打印，不能作为导入字段模板",
                    status_code=409,
                )
            if template.target_type != target_type:
                raise EltError("ELT_TEMPLATE_TARGET_MISMATCH", "模板目标与本次目标不一致")
            version = self._current_version(db, template, owner_user_id)
            template_source_features = load_json(version.source_features_json, {})
            template_preset_id = str(
                template_source_features.get("compatibility_preset_id") or ""
            ).strip()
            if (
                requested_preset_id
                and template_preset_id
                and requested_preset_id != template_preset_id
            ):
                raise EltError(
                    "ELT_TEMPLATE_PRESET_CONFLICT",
                    "个人模板已绑定兼容预设，不能同时指定另一个预设",
                )
            requested_preset_id = requested_preset_id or template_preset_id
            draft.update(
                {
                    "field_mappings": load_json(version.field_mappings_json, []),
                    "validation_rules": load_json(version.validation_rules_json, []),
                    "match_keys": load_json(version.match_keys_json, []),
                    "allowed_update_fields": load_json(version.allowed_update_fields_json, []),
                    "action_rules": load_json(version.action_rules_json, {}),
                }
            )
        if requested_preset_id:
            validate_compatibility_preset(
                requested_preset_id,
                target_type=target_type,
                upload_suffix=upload.suffix,
            )
            draft["compatibility_preset_id"] = requested_preset_id
        run = EltRun(
            id=checkpoint_run_id or new_id(),
            tenant_id=tenant_id_for_write(),
            owner_user_id=owner_user_id,
            upload_id=upload.id,
            template_id=template.id if template else None,
            template_version_id=version.id if version else None,
            target_type=target_type,
            status="queued",
            stage="queued",
            progress=0,
            file_sha256=upload.sha256,
            summary_json=dump_json(
                {
                    "file_name": upload.file_name,
                    "file_sha256": upload.sha256,
                    "batch_id": upload.batch_id,
                    "relative_path": upload.relative_path or upload.file_name,
                    "requested_target_type": "auto" if target_detection else target_type,
                    "target_detection": target_detection or {},
                    **(
                        {"intake_source": "reviewed_candidate"}
                        if source_dataset is not None
                        else {}
                    ),
                }
            ),
            draft_json=dump_json(draft),
            reversible=adapter.reversible,
        )
        db.add(run)
        db.flush()
        run_id = run.id
        tenant_id = tenant_id_for_write()
        companion_run: EltRun | None = None
        # A multi-sheet delivery workbook normally contains both a printable
        # delivery-note layout and customer/product facts in supporting tabs.
        # Auto detection previews those facts separately from the shipment
        # mapping, even when the primary run uses a saved import template.
        is_auto_shipment_preview = bool(
            source_dataset is None and target_detection and adapter.type == "shipment_records"
        )
        if is_auto_shipment_preview and upload.suffix.lower() in {".xlsx", ".xlsm"}:
            companion_adapter = get_adapter("customer_products")
            companion_draft: dict[str, Any] = {
                "field_mappings": [],
                "validation_rules": [],
                "match_keys": list(companion_adapter.default_match_keys),
                "allowed_update_fields": [],
                "action_rules": {"duplicate": "skip"},
                "target_config_id": None,
                "ocr_confirmed": False,
                "linked_preview": {
                    "kind": "shipment_companion_customer_products",
                    "parent_run_id": run_id,
                    "read_only": True,
                },
            }
            companion_run = EltRun(
                id=new_id(),
                tenant_id=tenant_id,
                owner_user_id=owner_user_id,
                upload_id=upload.id,
                target_type="customer_products",
                status="queued",
                stage="queued",
                progress=0,
                file_sha256=upload.sha256,
                summary_json=dump_json(
                    {
                        "file_name": upload.file_name,
                        "file_sha256": upload.sha256,
                        "batch_id": upload.batch_id,
                        "relative_path": upload.relative_path or upload.file_name,
                        "linked_from_shipment_preview": run_id,
                        "preview_only": True,
                    }
                ),
                draft_json=dump_json(companion_draft),
                reversible=companion_adapter.reversible,
            )
            db.add(companion_run)
            primary_summary = load_json(run.summary_json, {})
            primary_summary["linked_customer_products_preview"] = {
                "run_id": companion_run.id,
                "target_type": "customer_products",
                "status": "queued",
                "preview_only": True,
                "message": "正在从同一文件的附表生成客户及产品预演；不会写入客户库或产品库。",
            }
            run.summary_json = dump_json(primary_summary)
        db.commit()
        if source_dataset is not None:
            self._persist_source_snapshot(db, run, source_dataset)
        self._submit_preview(run_id, tenant_id, owner_user_id)
        if companion_run is not None:
            self._submit_preview(companion_run.id, tenant_id, owner_user_id)
        db.expire_all()
        return cast("dict[str, Any]", self.get_run(db, run_id=run_id, owner_user_id=owner_user_id))

    @staticmethod
    def _update_linked_companion_summary(
        db: Session,
        run: EltRun,
        *,
        status: str,
    ) -> None:
        update_linked_companion_summary(db, run, status=status)

    @staticmethod
    def _record_preview_metrics(run: EltRun, started_at: float, *, status: str) -> None:
        try:
            from app.utils.metrics import (
                elt_llm_degradations_total,
                elt_rows_total,
                elt_run_duration_seconds,
                elt_runs_total,
            )

            elt_runs_total.labels("preview", run.target_type, status).inc()
            elt_run_duration_seconds.labels("preview", run.target_type).observe(
                max(0.0, time.monotonic() - started_at)
            )
            if status == "success":
                for decision, count in (
                    ("new", run.new_rows),
                    ("update", run.update_rows),
                    ("skip", run.skip_rows),
                    ("error", run.error_rows),
                ):
                    if count:
                        elt_rows_total.labels(run.target_type, decision).inc(count)
                summary = load_json(run.summary_json, {})
                if summary.get("llm_degraded"):
                    elt_llm_degradations_total.labels(run.target_type).inc()
        except RECOVERABLE_ERRORS:
            logger.debug("ETL preview metrics unavailable", exc_info=True)

    def _suggest_mappings(
        self, dataset: ParsedDataset, adapter: TargetAdapter
    ) -> list[dict[str, Any]]:
        return suggest_mappings(dataset, adapter)

    def _row_context(self, run: EltRun, upload: EltUpload, source_row: int) -> dict[str, Any]:
        return row_context(run, upload, source_row)
