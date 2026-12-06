"""平台办公文件解析：统一调度 office full-read 员工 Mod。"""

from __future__ import annotations

import codecs
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

from app.domain.workbook_write_contract import WORKBOOK_READER
from app.utils.operational_errors import RECOVERABLE_ERRORS

logger = logging.getLogger(__name__)

OFFICE_UPLOAD_SUFFIXES = frozenset(
    {".xlsx", ".xlsm", ".xls", ".csv", ".tsv", ".docx", ".doc", ".pdf", ".pptx", ".ppt"}
)

EMPLOYEE_BY_SUFFIX: dict[str, str] = {
    ".xlsx": WORKBOOK_READER,
    ".xlsm": WORKBOOK_READER,
    ".xls": WORKBOOK_READER,
    ".csv": "csv-full-read-employee",
    ".tsv": "csv-full-read-employee",
    ".docx": "word-full-read-employee",
    ".doc": "word-full-read-employee",
    ".pdf": "pdf-full-read-employee",
    ".pptx": "ppt-full-read-employee",
    ".ppt": "ppt-full-read-employee",
}


def resolve_office_read_employee(filename: str) -> str:
    suffix = Path(str(filename or "")).suffix.lower()
    return EMPLOYEE_BY_SUFFIX.get(suffix, "")


def is_office_docking_file(filename: str) -> bool:
    return Path(str(filename or "")).suffix.lower() in OFFICE_UPLOAD_SUFFIXES


def read_workspace_output_files(
    workspace_root: str,
    file_paths: list[str],
    *,
    max_bytes: int = 2_097_152,
) -> list[dict[str, Any]]:
    from fastapi import HTTPException

    from app.infrastructure.workspace import (
        resolve_existing_file_under_root,
    )
    from app.infrastructure.workspace import (
        workspace_root as configured_workspace_root,
    )

    if type(max_bytes) is not int or not 0 < max_bytes <= 2_097_152:
        raise ValueError("Office output preview budget must be between 1 and 2097152 bytes")
    base = configured_workspace_root()
    out: list[dict[str, Any]] = []
    for raw in file_paths:
        raw_path = str(raw or "").strip()
        if not raw_path:
            continue
        normalized = raw_path.replace("\\", "/")
        base_text = base.as_posix().rstrip("/")
        if normalized.startswith(f"{base_text}/"):
            rel = normalized[len(base_text) + 1 :]
        elif normalized.startswith("/") or (len(normalized) >= 3 and normalized[1:3] == ":/"):
            out.append({"path": raw_path, "kind": "text", "error": "invalid_path"})
            continue
        else:
            rel = normalized.lstrip("/")
        try:
            path = resolve_existing_file_under_root(base, rel)
        except FileNotFoundError:
            out.append({"path": rel, "kind": "text", "error": "file_not_found"})
            continue
        except (ValueError, OSError, HTTPException):
            out.append({"path": rel, "kind": "text", "error": "invalid_path"})
            continue
        try:
            with path.open("rb") as handle:
                before = os.fstat(handle.fileno())
                sampled = handle.read(max_bytes + 1)
                after = os.fstat(handle.fileno())
        except OSError:
            out.append({"path": rel, "kind": "text", "error": "read_failed"})
            continue
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            out.append({"path": rel, "kind": "text", "error": "output_changed_during_read"})
            continue
        truncated = len(sampled) > max_bytes
        blob = sampled[:max_bytes]
        evidence = {
            "byte_size": after.st_size,
            "read_bytes": len(blob),
            "truncated": truncated,
            "complete": not truncated,
            "status": "partial" if truncated else "complete",
        }
        suffix = path.suffix.lower()
        if suffix == ".json" and not truncated:
            import json

            try:
                parsed = json.loads(blob.decode("utf-8", errors="replace"))
                out.append(
                    {
                        "path": rel,
                        "kind": "json",
                        "json": parsed if isinstance(parsed, dict) else {"value": parsed},
                        **evidence,
                    }
                )
                continue
            except json.JSONDecodeError:
                pass
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        text = decoder.decode(blob, final=not truncated)
        item = {"path": rel, "kind": "text", "text": text, **evidence}
        if truncated:
            item.update(
                {
                    "error": "output_truncated",
                    "readback_required": True,
                    "readback_path": rel,
                    "next_byte_offset": len(blob) - len(decoder.getstate()[0]),
                    "source_format": suffix.lstrip("."),
                    "json_parse_status": "not_attempted_truncated"
                    if suffix == ".json"
                    else "not_applicable",
                }
            )
        out.append(item)
    return out


_OFFICE_ACTION_RE = re.compile(r"导入|入库|解析办公")
_OFFICE_PATH_RE = re.compile(
    r"@?((?:[^\s'\"<>])+?\.(?:xlsx|xlsm|xls|csv|tsv|docx|doc|pdf|pptx|ppt))"
    r"(?=$|[\s,，。.!！?？]|导入|入库)",
    re.IGNORECASE,
)
_SHEET_LABEL_RE = re.compile(r"(?:工作表|sheet)\s*[:：]?\s*([^\s,，。]+)", re.IGNORECASE)
_PREVIEW_READY = "preview_ready"
_PREVIEW_FAILED = {"failed", "error", "interrupted"}


def is_office_elt_chat_message(message: str) -> bool:
    text = str(message or "")
    return bool(_OFFICE_ACTION_RE.search(text) and _OFFICE_PATH_RE.search(text))


def _resolve_office_path(file_path: str) -> Path:
    from urllib.parse import unquote

    from app.application.elt.errors import EltError
    from app.infrastructure.workspace import resolve_existing_workspace_file, workspace_root

    raw = unquote(str(file_path or "").strip()).replace("\\", "/")
    if raw.startswith("@"):
        raw = raw[1:]
    root = workspace_root().as_posix().rstrip("/")
    if raw.startswith(f"{root}/"):
        raw = raw[len(root) + 1 :]
    raw = raw.lstrip("/")
    try:
        return resolve_existing_workspace_file(raw)
    except FileNotFoundError as exc:
        raise EltError("ELT_UPLOAD_MISSING", "找不到要入库的办公文件", status_code=404) from exc
    except (ValueError, OSError) as exc:
        raise EltError("ELT_UPLOAD_PATH_INVALID", "办公文件路径无效") from exc


def _elt_parse_path(path: Path) -> tuple[Path, Path | None]:
    if path.suffix.lower() != ".xls":
        return path, None
    from uuid import uuid4

    from app.application.elt.errors import EltError, ReviewedExcelError
    from app.application.reviewed_excel_legacy import ensure_slice_workbook
    from app.utils.path_io.path_utils import get_app_data_dir

    try:
        data, _receipt = ensure_slice_workbook(path.read_bytes())
    except ReviewedExcelError as exc:
        raise EltError("ELT_FILE_TYPE_UNSUPPORTED", str(exc)) from exc
    # 转换后的工作簿必须落在 ELT 受信根内，否则后续 resolve_elt_path 会拒绝系统临时目录。
    staging_root = Path(get_app_data_dir()).resolve() / "temp_excel"
    staging_root.mkdir(parents=True, exist_ok=True)
    converted = staging_root / f"{path.stem}-{uuid4().hex}.xlsx"
    converted.write_bytes(data)
    return converted, converted


def _elt_target(detection: dict[str, Any], suffix: str) -> str:
    from app.application.elt.parsers import KNOWLEDGE_ONLY_SUFFIXES

    target = str(detection.get("target_type") or "")
    if suffix in KNOWLEDGE_ONLY_SUFFIXES:
        return "knowledge"
    if target in {
        "products",
        "customers",
        "customer_products",
        "shipment_records",
        "attendance",
        "purchase_orders",
        "knowledge",
    }:
        return target
    # 未确认的文件（配方单、财务台账等）没有匹配的业务主数据目标：
    # 退回知识库，避免把逐笔流水或工艺记录写进产品/客户表。
    return "knowledge"


def _worksheet_templates(path: Path) -> list[dict[str, str]]:
    if path.suffix.lower() not in {".xlsx", ".xlsm"}:
        return []
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        templates: list[dict[str, str]] = []
        for worksheet in workbook.worksheets:
            if getattr(worksheet, "sheet_state", "visible") in {"hidden", "veryHidden"}:
                continue
            title = str(worksheet.title)
            templates.append({"id": title, "label": title, "sheet": title})
        return templates
    finally:
        workbook.close()


def _attendance_confirmation_templates(path: Path) -> list[dict[str, str]]:
    parse_path, cleanup = _elt_parse_path(path)
    try:
        return _worksheet_templates(parse_path)
    finally:
        if cleanup is not None:
            cleanup.unlink(missing_ok=True)


def _one_sheet(data: bytes, sheet: str) -> bytes:
    from io import BytesIO

    from openpyxl import load_workbook

    from app.application.elt.errors import EltConflict

    workbook = load_workbook(BytesIO(data))
    try:
        if not any(ws.title == sheet and ws.sheet_state == "visible" for ws in workbook.worksheets):
            raise EltConflict("ELT_PREVIEW_CHANGED", f"工作表“{sheet}”已变更，请重新解析选择。")
        for name in list(workbook.sheetnames):
            if name != sheet:
                del workbook[name]
        out = BytesIO()
        workbook.save(out)
        return out.getvalue()
    finally:
        workbook.close()


def _stage_bytes(path: Path, template: dict[str, Any] | None) -> tuple[bytes, str]:
    data = path.read_bytes()
    name = path.name
    suffix = path.suffix.lower()
    if suffix == ".xls":
        from app.application.elt.errors import EltError, ReviewedExcelError
        from app.application.reviewed_excel_legacy import ensure_slice_workbook

        try:
            data, _receipt = ensure_slice_workbook(data)
        except ReviewedExcelError as exc:
            raise EltError("ELT_FILE_TYPE_UNSUPPORTED", str(exc)) from exc
        name = f"{path.stem}.xlsx"
        suffix = ".xlsx"
    if template and suffix in {".xlsx", ".xlsm"}:
        sheet = str(template.get("sheet") or "")
        data = _one_sheet(data, sheet)
        name = f"{Path(name).stem}-{sheet or 'sheet'}{suffix}"
    return data, name


def parse_office_file_elt(file_path: str) -> dict[str, Any]:
    """Parse one office file with the docking ELT parser. Worksheets stay optional."""
    from app.application.elt.parsers import parse_file
    from app.application.elt.target_detection import detect_elt_target

    path = _resolve_office_path(file_path)
    parse_path, cleanup = _elt_parse_path(path)
    try:
        detection = detect_elt_target(parse_path)
        target = _elt_target(detection, parse_path.suffix.lower())
        dataset = parse_file(parse_path, target_type=target)
        try:
            row_count = len(dataset.rows or [])
            headers = [str(item) for item in (dataset.headers or [])[:12]]
            warnings = [
                str(item.get("message") if isinstance(item, dict) else item)
                for item in (dataset.warnings or [])[:4]
            ]
        finally:
            dataset.close()
        templates = _worksheet_templates(parse_path)
    finally:
        if cleanup is not None:
            cleanup.unlink(missing_ok=True)
    return {
        "pipeline": "elt",
        "file_path": file_path,
        "file_name": path.name,
        "target_type": target,
        "detection": detection,
        "templates": templates,
        "selected_template_index": -1,
        "row_count": row_count,
        "headers": headers,
        "warnings": warnings,
        "template_candidate": str(detection.get("document_type") or "") == "recipe_sheet",
        "summary": f"ELT 已解析 {path.name}，{row_count} 行。工作表模板可选，当前未选用。",
    }


def _preview_ready(run: dict[str, Any] | None) -> bool:
    return (
        run is not None
        and str(run.get("status") or "") == _PREVIEW_READY
        and bool(run.get("preview_revision"))
    )


def _await_office_preview(service: Any, db: Any, run_id: str, owner: int, wait_seconds: float):
    if wait_seconds <= 0 or not run_id:
        return None
    deadline = time.monotonic() + wait_seconds
    last = None
    while time.monotonic() < deadline:
        time.sleep(0.4)
        expire = getattr(db, "expire_all", None)
        if callable(expire):
            expire()
        last = service.get_run(db, run_id=run_id, owner_user_id=owner)
        if _preview_ready(last):
            return last
        if str((last or {}).get("status") or "") in _PREVIEW_FAILED:
            return None
    return last if _preview_ready(last) else None


def _plan_from_preview(
    owned_path: str,
    *,
    file_name: str,
    owner: int,
    upload_id: str,
    run: dict[str, Any],
    detection: dict[str, Any],
    sha: str,
) -> dict[str, Any] | None:
    from app.application.elt.auto_ingest_service import get_auto_ingest_service
    from app.application.elt.errors import EltError
    from app.request_active_mod_ctx import get_request_active_mod_id

    try:
        knowledge = get_auto_ingest_service().knowledge_plan(
            path=Path(owned_path),
            file_name=file_name,
            note="",
            owner_user_id=owner,
            owned_upload_user_id=owner,
            allow_model=False,
        )
    except EltError:
        logger.debug("office elt knowledge plan skipped", exc_info=True)
        return None
    return {
        "run_id": str(run.get("id") or run.get("run_id") or ""),
        "upload_id": upload_id,
        "preview_revision": str(run.get("preview_revision") or ""),
        "target_type": str(run.get("target_type") or detection.get("target_type") or ""),
        "detection": detection,
        "name": file_name,
        "note": "",
        "mod_id": get_request_active_mod_id(),
        "candidate_sha256": sha,
        "knowledge": knowledge,
        "valid_rows_only": True,
    }


def _is_template_candidate(parsed: dict[str, Any]) -> bool:
    raw_detection = parsed.get("detection")
    detection = raw_detection if isinstance(raw_detection, dict) else {}
    return str(detection.get("document_type") or "") == "recipe_sheet"


def _save_template_candidate(
    path: Path, parsed: dict[str, Any], *, tenant_id: int, template: dict[str, Any] | None = None
) -> dict[str, Any]:
    """把生产/配方版式写入模版库，供智能对话生成客户实际生产表。"""
    from app.application.office_template_ingest_app_service import (
        ingest_office_bytes_to_template_library,
    )
    from app.infrastructure.tenant_scope import tenant_scope

    raw_detection = parsed.get("detection")
    detection = raw_detection if isinstance(raw_detection, dict) else {}
    selected_sheet = str((template or {}).get("sheet") or "")
    template_name = (
        selected_sheet or str(detection.get("sheet_name") or path.stem or "生产模板").strip()
    )
    headers = [str(item).strip() for item in (parsed.get("headers") or []) if str(item).strip()]
    field_override = (
        [{"label": header, "value": "", "type": "dynamic"} for header in headers]
        if headers and not template
        else None
    )
    scoped_file = _stage_bytes(path, template) if template else None
    try:
        with tenant_scope(int(tenant_id)):
            payload_bytes, filename = scoped_file or (path.read_bytes(), path.name)
            payload, _code = ingest_office_bytes_to_template_library(
                file_body=payload_bytes,
                filename=filename,
                template_name=template_name,
                source="elt_recipe_template",
                field_override=field_override,
            )
    except RECOVERABLE_ERRORS:
        logger.exception("生产模版入库失败")
        payload, _code = {"success": False, "message": "模版库入库失败", "ingested": False}, 500
    template_row = payload.get("template")
    template_id = (
        template_row.get("db_id", template_row.get("id"))
        if isinstance(template_row, dict)
        else None
    )
    if (
        not 200 <= _code < 300
        or payload.get("success") is not True
        or payload.get("ingested") is False
    ):
        status = "failed"
    elif payload.get("ingested") is True and type(template_id) is int and template_id > 0:
        status = "ingested"
    else:
        status = "unknown"
    return {
        "pipeline": "template",
        "status": status,
        "file_name": path.name,
        "template_name": template_name,
        "template_candidate": True,
        "template_ingest": payload,
        "auto_ingest": {
            "status": "applied" if status == "ingested" else status,
            "business": {"target_type": "template"},
            "knowledge": {},
        },
    }


def save_office_file_elt(
    file_path: str,
    *,
    tenant_id: int,
    owner_user_id: int,
    template_index: int = -1,
    expected_sheet: str | None = None,
    parsed: dict[str, Any] | None = None,
    attendance_only: bool = False,
    preview_wait_seconds: float = 180,
    client_disconnected: bool = False,
    submission_origin: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Stage the file and queue one docking approval. A disconnect does not skip the queue.

    The write stays on ``submit_docking_write``: status ``awaiting_approval``, titled
    ``数据对接入库：{file}``. Approval releases the existing ELT batch. There is no
    immediate ``start_background`` write. A preview that is not ready is omitted, so
    release keeps the existing ``ELT_CANDIDATE_REQUIRED`` gate instead of a side door.
    """
    _ = client_disconnected
    from io import BytesIO

    from app.application.elt.docking_approval import submit_docking_write
    from app.application.elt.errors import EltConflict
    from app.application.elt.optional_template import choose_optional_template
    from app.application.elt.service import get_elt_service
    from app.db.session import get_db
    from app.infrastructure.tenant_scope import tenant_scope

    if attendance_only:
        from app.application.elt.upload_content_gate import check_stored_content

        path = _resolve_office_path(file_path)
        suffix = path.suffix.lower()
        if suffix not in {".xls", ".xlsx", ".xlsm"}:
            raise EltConflict("ELT_TARGET_MISMATCH", "考勤确认仅支持 Excel 工作簿")
        if suffix != ".xls":
            check_stored_content(path, suffix)
        templates = _attendance_confirmation_templates(path) if template_index != -1 else []
        parsed = {}
    else:
        if parsed is None:
            parsed = parse_office_file_elt(file_path)
        path = _resolve_office_path(str(parsed.get("file_path") or file_path))
        templates = [item for item in (parsed.get("templates") or []) if isinstance(item, dict)]
    chosen = choose_optional_template(templates, template_index)
    if (attendance_only and template_index != -1 and chosen is None) or (
        expected_sheet is not None and (chosen is None or chosen.get("sheet") != expected_sheet)
    ):
        raise EltConflict("ELT_PREVIEW_CHANGED", "所选工作表已变化，请重新解析选择。")
    if not attendance_only and _is_template_candidate(parsed):
        return _save_template_candidate(path, parsed, tenant_id=int(tenant_id), template=chosen)
    template_id = str(chosen.get("id") or "") if isinstance(chosen, dict) else ""
    payload, staged_name = _stage_bytes(path, chosen if isinstance(chosen, dict) else None)
    if attendance_only:
        from app.application.elt.attendance_pipeline import has_attendance_matrix
        from app.application.elt.target_detection import detect_workbook_target

        detection = detect_workbook_target(BytesIO(payload), suffix=Path(staged_name).suffix.lower())
        target = str(detection.get("target_type") or "")
        if target in {"abnormal", "dynamic_table", "knowledge"} and has_attendance_matrix(payload):
            target = "attendance"
            detection = {"target_type": target, "reason": "monthly_mark_matrix", "confirmed": True}
        if target != "attendance":
            raise EltConflict("ELT_TARGET_MISMATCH", "所选内容未识别为考勤表，请重新解析并确认目标")
    else:
        detection = dict(parsed.get("detection") or {})
        target = str(parsed.get("target_type") or _elt_target(detection, path.suffix.lower()))
    service = get_elt_service()
    plan = None
    owned_path = ""
    with tenant_scope(int(tenant_id)):
        with get_db() as db:
            upload = service.save_upload(
                db,
                owner_user_id=int(owner_user_id),
                file_name=staged_name,
                content_type=None,
                stream=BytesIO(payload),
            )
            owned = service._owned_upload(db, str(upload["upload_id"]), int(owner_user_id))
            owned_path = str(owned.storage_path)
            preview = service.create_preview(
                db,
                owner_user_id=int(owner_user_id),
                upload_id=str(upload["upload_id"]),
                target_type=target,
            )
            run = (
                preview
                if _preview_ready(preview)
                else _await_office_preview(
                    service,
                    db,
                    str(preview.get("id") or ""),
                    int(owner_user_id),
                    preview_wait_seconds,
                )
            )
            if _preview_ready(run):
                plan = _plan_from_preview(
                    owned_path,
                    file_name=staged_name,
                    owner=int(owner_user_id),
                    upload_id=str(upload["upload_id"]),
                    run=run,
                    detection=detection or {"target_type": target},
                    sha=str(getattr(owned, "sha256", "") or run.get("file_sha256") or ""),
                )
    receipt = submit_docking_write(
        owner_user_id=int(owner_user_id),
        tenant_id=int(tenant_id),
        source_path=owned_path,
        file_name=staged_name,
        template_id=template_id,
        prepared_plan=plan,
        owned_upload_user_id=int(owner_user_id),
        submission_origin=submission_origin,
    )
    return {
        "pipeline": "elt",
        "status": receipt.get("status"),
        "batch_id": receipt.get("batch_id"),
        "approval_request_id": receipt.get("approval_request_id"),
        "template_id": template_id,
        "selected_template_index": template_index if chosen else -1,
        "prepared": plan is not None,
        "auto_ingest": receipt,
        "file_name": staged_name,
    }


def _office_actor(runtime_context: dict[str, Any] | None) -> tuple[int, int] | None:
    ctx = runtime_context or {}
    owner = ctx.get("local_user_id", ctx.get("user_id"))
    tenant = ctx.get("tenant_id")
    if owner is None or tenant is None or isinstance(owner, bool) or isinstance(tenant, bool):
        return None
    try:
        owner_i = int(owner)
        tenant_i = int(tenant)
    except (TypeError, ValueError):
        return None
    if owner_i <= 0 or tenant_i <= 0:
        return None
    return tenant_i, owner_i


def _sheet_index(message: str, templates: list[dict[str, Any]]) -> int:
    from app.application.elt.errors import EltError

    match = _SHEET_LABEL_RE.search(_OFFICE_PATH_RE.sub(" ", message, count=1))
    if not match:
        return -1
    label = match.group(1)
    for index, item in enumerate(templates):
        if label in {
            str(item.get("label") or ""),
            str(item.get("sheet") or ""),
            str(item.get("id") or ""),
        }:
            return index
    raise EltError("ELT_WORKSHEET_NOT_FOUND", f"找不到可选工作表“{label}”，请核对表名。")


def _office_reply(text: str, *, success: bool) -> dict[str, Any]:
    return {
        "success": success,
        "response": text,
        "text": text,
        "thinking_steps": "[调用工具: elt/office_parse]",
        "action": "office_parse_elt",
        "trace_intent": "office_parse_elt",
    }


def office_submission_origin(context: dict[str, Any], message: str) -> dict[str, str]:
    """Bind the staged approval to host-supplied execution identity, without credentials."""
    from app.domain.task_lifecycle.agent_runtime_contract import canonical_digest as canonical_hash

    origin = {key: str(context.get(key) or "") for key in ("run_id", "step_id", "idempotency_key")}
    return {**origin, "request_sha256": canonical_hash(message)} if all(origin.values()) else {}


def office_chat_elt_reply(
    message: str, runtime_context: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Deterministic office import. A miss returns None; a hit never calls the model."""
    if not is_office_elt_chat_message(message):
        return None
    match = _OFFICE_PATH_RE.search(str(message))
    rel = match.group(1) if match else ""
    wants_save = bool(re.search(r"导入|入库", str(message)))
    from app.application.elt.errors import EltError

    try:
        parsed = parse_office_file_elt(rel)
        if not wants_save:
            labels = "、".join(str(item.get("label") or "") for item in parsed["templates"]) or "无"
            return _office_reply(
                f"已用 ELT 解析 {parsed['file_name']}。可选工作表模板：{labels}。未选用模板，保存后才会提交入库审批。",
                success=True,
            )
        actor = _office_actor(runtime_context)
        if actor is None:
            return _office_reply("处理失败：需要登录后再入库。", success=False)
        tenant_id, owner = actor
        if _is_template_candidate(parsed):
            return _office_reply("配方模板请在办公文件面板确认后保存到模版库。", success=False)
        saved = save_office_file_elt(
            rel,
            tenant_id=tenant_id,
            owner_user_id=owner,
            template_index=_sheet_index(str(message), parsed["templates"]),
            parsed=parsed,
            submission_origin=office_submission_origin(runtime_context or {}, message),
        )
        data = {key: saved.get(key) for key in ("approval_request_id", "batch_id", "status")}
        if data["status"] != "awaiting_approval" or not all(
            isinstance(data[key], str) and data[key].strip()
            for key in ("approval_request_id", "batch_id")
        ):
            reply = _office_reply("入库审批回执尚未核实，请核对原任务。", success=False)
            reply.update(data=data, execution_state="unknown", reconciliation_required=True)
            return reply
        reply = _office_reply(
            f"已提交审批：数据对接入库：{saved.get('file_name') or parsed.get('file_name')}。通过后才会写入，驳回不写入。",
            success=True,
        )
        reply["data"] = data
        return reply
    except EltError as exc:
        return _office_reply(f"处理失败：{exc.message}", success=False)
    except RECOVERABLE_ERRORS:
        logger.exception("office elt chat path failed")
        return _office_reply("处理失败：办公文件入库没有完成。", success=False)


def registered_office_stage(user_message: str, runtime_context: dict) -> dict:
    """Bind the office-stage write to the authenticated actor and tenant."""
    from app.infrastructure.auth.agent_mod_scope import AgentModAuthorizationError, _bound_actor
    from app.infrastructure.tenant_scope import tenant_scope

    try:
        actor = _bound_actor(runtime_context)
        tenant_id = int(runtime_context.get("tenant_id") or 0)
        if tenant_id <= 0 or int(actor.tenant_id or 0) != tenant_id:
            raise AgentModAuthorizationError("企业范围与登录账号不一致")
        context = {**runtime_context, "local_user_id": int(actor.id), "tenant_id": tenant_id}
    except (AgentModAuthorizationError, AttributeError, TypeError, ValueError):
        return {"success": False, "message": "需要有效的企业登录身份"}
    with tenant_scope(tenant_id):
        result = office_chat_elt_reply(user_message, context)
    return result or {"success": False, "message": "原始请求缺少办公文件或导入意图"}
