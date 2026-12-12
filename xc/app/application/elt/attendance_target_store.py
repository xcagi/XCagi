"""Atomic receipts for new imports into the original installed attendance store."""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from app.application.elt.errors import EltConflict
from app.db.models.user import User
from app.mod_sdk.attendance_account_binding import bind_attendance_owner, resolve_attendance_owner

TARGET_KEY = "attendance_target"
MOD_ID = "attendance-industry"


def changed() -> EltConflict:
    return EltConflict(
        "ELT_ATTENDANCE_TARGET_CHANGED", "考勤正式目标或账号归属已变化，请重新预演并确认"
    )


def _target_unavailable() -> EltConflict:
    return EltConflict(
        "ELT_ATTENDANCE_RECEIPT_UNAVAILABLE", "原考勤目标库暂不可读，保持未知状态，未重复写入或删除"
    )


def installed_target() -> dict:
    from app.infrastructure.mods.mod_manager import get_mod_manager, import_mod_backend_py

    source = get_mod_manager().resolve_mod_directory(MOD_ID)
    if not source:
        raise EltConflict("ELT_ATTENDANCE_TARGET_MISSING", "请先安装正式考勤模块再预演")
    root = Path(source).resolve()
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("id") != MOD_ID or not manifest.get("version"):
        raise changed()
    if type(manifest.get("elt_target_contract")) is not int or manifest["elt_target_contract"] != 2:
        raise EltConflict(
            "ELT_ATTENDANCE_TARGET_CONTRACT_MISSING", "请先更新考勤模块，再重新预演并确认导入"
        )
    digest = hashlib.sha256((root / "manifest.json").read_bytes())
    for file in sorted((root / "backend").rglob("*.py")):
        digest.update(file.relative_to(root).as_posix().encode())
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    backend = import_mod_backend_py(str(root), MOD_ID, "database")
    path = Path(backend.get_database_path()).resolve()
    return {
        "version": 2,
        "mod_id": MOD_ID,
        "mod_version": str(manifest["version"]),
        "mod_path": str(root),
        "source_sha256": digest.hexdigest(),
        "db_path": str(path),
    }


def capture_target(db, *, tenant_id: int, owner_user_id: int) -> dict:
    from app.db.session import get_host_db

    del db
    target = installed_target()
    path = Path(target["db_path"])
    try:
        if path.is_file():
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
                for table in ("attendance_employees", "attendance_departments"):
                    columns = {row[1] for row in conn.execute("PRAGMA table_info(" + table + ")")}
                    if (
                        columns
                        and "owner_user_id" not in columns
                        and conn.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone()
                    ):
                        raise EltConflict(
                            "ELT_ATTENDANCE_TARGET_OWNERSHIP_UNVERIFIED",
                            "正式考勤库仍有未核对归属的历史名册，请先在正式模块核对归属",
                        )
    except (sqlite3.Error, OSError) as exc:
        raise _target_unavailable() from exc
    with get_host_db() as host_db:
        user = (
            host_db.query(User)
            .filter(User.id == owner_user_id, User.tenant_id == tenant_id, User.is_active.is_(True))
            .populate_existing()
            .first()
        )
        if user is None:
            raise changed()
        try:
            owner = resolve_attendance_owner(Path(target["db_path"]), user)
        except (sqlite3.Error, OSError) as exc:
            raise _target_unavailable() from exc
        if not owner:
            raise changed()
        return {
            **target,
            "tenant_id": tenant_id,
            "owner_user_id": owner_user_id,
            "owner_key": owner,
        }


def verify_target(db, target: dict, *, tenant_id: int, owner_user_id: int) -> None:
    if not isinstance(target, dict) or target != capture_target(
        db, tenant_id=tenant_id, owner_user_id=owner_user_id
    ):
        raise changed()


def require_context_target(context: dict) -> dict:
    target = context.get(TARGET_KEY)
    if (
        not isinstance(target, dict)
        or target.get("version") != 2
        or type(target.get("tenant_id")) is not int
        or type(target.get("owner_user_id")) is not int
        or target["tenant_id"] != context.get("tenant_id")
        or target["owner_user_id"] != context.get("owner_user_id")
        or not str(target.get("owner_key") or "").strip()
    ):
        raise changed()
    if any(target.get(key) != value for key, value in installed_target().items()):
        raise changed()
    return target


def scoped_business_id(target: dict, business_id: str) -> str:
    return hashlib.sha256(
        f"{target['tenant_id']}:{target['owner_user_id']}:{business_id}".encode()
    ).hexdigest()


def execution_row(row) -> dict:
    from app.application.elt.service_support import load_json

    payload = load_json(row.normalized_json, {})
    provenance = load_json(row.provenance_json, {})
    return {
        **payload,
        "source_row": row.source_row,
        "source_sheet": row.source_sheet,
        "slice_id": (provenance.get("slice") or {}).get("slice_id"),
        "validation_result": load_json(row.validation_json, []),
    }


TABLE_SQL = {
    table: {
        "image": "SELECT * FROM " + table + " WHERE id=?",
        "exists": "SELECT 1 FROM " + table + " WHERE id=?",
        "owner": "SELECT id FROM " + table + " WHERE employee_name=? AND owner_user_id=?",
        "set_owner": "UPDATE " + table + " SET owner_user_id=? WHERE id=?",
        "delete_owned": "DELETE FROM " + table + " WHERE id=? AND owner_user_id=?",
    }
    for table in (
        "attendance_daily_records",
        "attendance_monthly_marks",
        "attendance_employees",
        "attendance_departments",
        "attendance_import_batches",
    )
}
TABLES = frozenset(TABLE_SQL)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _conflict() -> EltConflict:
    return EltConflict(
        "ELT_ATTENDANCE_RECEIPT_CHANGED", "原考勤逐行回执与正式数据不一致，未重复写入或删除"
    )


class AttendanceRollbackConflict(EltConflict):
    """The local rollback transaction was definitively aborted before any commit."""


def matches_original_receipt(receipt: dict, original: dict) -> bool:
    # The host includes invalid preview rows in its final error count; the target
    # receipt covers only the explicitly approved valid rows that were written.
    return all(receipt.get(key) == value for key, value in original.items() if key != "error_rows")


def _sqlite_id(value: object) -> bool:
    return type(value) is int and -(2**63) <= value < 2**63


def _image(conn, table: str, row_id: int) -> dict:
    if table not in TABLES or not _sqlite_id(row_id):
        raise _conflict()
    cursor = conn.execute(TABLE_SQL[table]["image"], (row_id,))
    row = cursor.fetchone()
    if row is None:
        raise _conflict()
    return dict(zip((column[0] for column in cursor.description), row, strict=True))


def _entry(conn, table: str, row_id: int, *, created: bool) -> dict:
    return {
        "table": table,
        "id": row_id,
        "created": created,
        "sha256": _digest(_image(conn, table, row_id)),
    }


def _schema(conn) -> None:
    from app.application.attendance_import_app_service import _ensure_schema
    from app.application.elt.attendance_pipeline import _ensure_monthly_schema
    from app.mod_sdk.attendance_owner_schema import upgrade_unique_constraints
    from app.mod_sdk.attendance_roster import ensure_roster_schema

    ensure_roster_schema(conn)
    for table in ("attendance_employees", "attendance_departments"):
        columns = {row[1] for row in conn.execute("PRAGMA table_info(" + table + ")")}
        if "owner_user_id" not in columns:
            conn.execute(
                "ALTER TABLE " + table + " ADD COLUMN owner_user_id TEXT NOT NULL DEFAULT ''"
            )
        if table == "attendance_employees" and "hrm_departed_at" not in columns:
            conn.execute("ALTER TABLE attendance_employees ADD COLUMN hrm_departed_at TEXT")
        upgrade_unique_constraints(conn, table)
    # Upgrade owner uniqueness first; the legacy importer must not rebuild the
    # official roster and discard its additional columns or stable row IDs.
    _ensure_schema(conn)
    _ensure_monthly_schema(conn)
    for table in ("attendance_daily_records", "attendance_monthly_marks"):
        columns = {row[1] for row in conn.execute("PRAGMA table_info(" + table + ")")}
        if "owner_user_id" not in columns:
            conn.execute(
                "ALTER TABLE " + table + " ADD COLUMN owner_user_id TEXT NOT NULL DEFAULT ''"
            )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS attendance_elt_receipts ("
        "run_id TEXT PRIMARY KEY, tenant_id INTEGER NOT NULL, owner_user_id INTEGER NOT NULL, "
        "request_sha256 TEXT NOT NULL, receipt_json TEXT NOT NULL, rolled_back INTEGER NOT NULL DEFAULT 0)"
    )


def _verify_rows(conn, receipt: dict) -> None:
    target = receipt["target_binding"]
    owner = target["owner_key"]
    proofs = receipt.get("row_receipts")
    if (
        not isinstance(proofs, list)
        or not proofs
        or type(receipt.get("executed")) is not int
        or receipt["executed"] != len(proofs)
    ):
        raise _conflict()
    binding = conn.execute(
        "SELECT owner_key FROM attendance_account_bindings WHERE tenant_id=? AND account_id=?",
        (target["tenant_id"], target["owner_user_id"]),
    ).fetchone()
    if binding != (owner,):
        raise _conflict()
    if (
        _digest(_image(conn, "attendance_import_batches", receipt["batch_id"]))
        != receipt["batch_sha256"]
    ):
        raise _conflict()
    source = receipt.get("source_file")
    if not isinstance(source, str) or not source:
        raise _conflict()
    seen_entities = set()
    for proof in proofs:
        if (
            not isinstance(proof, dict)
            or not isinstance(proof.get("business_id"), str)
            or not proof["business_id"]
            or not isinstance(proof.get("entities"), list)
        ):
            raise _conflict()
        entities = proof["entities"]
        if any(
            not isinstance(item, dict) or type(item.get("created")) is not bool for item in entities
        ):
            raise _conflict()
        employees = sum(item.get("table") == "attendance_employees" for item in entities)
        if employees != 1:
            # Every approved attendance row needs exactly one employee proof.
            raise _conflict()
        row_source = f"{source}:{proof['business_id']}"
        for item in entities:
            image = _image(conn, item["table"], item["id"])
            identity = (item["table"], item["id"])
            first_seen = identity not in seen_entities
            expected_source = (
                row_source
                if item["table"] in ("attendance_daily_records", "attendance_monthly_marks")
                else source
            )
            if item["created"] != (first_seen and image.get("source_file") == expected_source):
                raise _conflict()
            seen_entities.add(identity)
            if image.get("owner_user_id") != owner or _digest(image) != item["sha256"]:
                raise _conflict()


def _validate_receipt_value(value: object, depth: int = 0) -> None:
    # The deepest v2 fields are row_receipts[].entities[].<scalar>. Reject
    # unsupported nesting before recursive comparison or output projection.
    if depth > 5:
        raise _conflict()
    if isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            _validate_receipt_value(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_receipt_value(item, depth + 1)
    elif isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, float) and not math.isfinite(value):
        raise _conflict()


def _parse_receipt_json(raw: object) -> dict:
    if not isinstance(raw, (str, bytes, bytearray)):
        raise _conflict()
    try:
        receipt = json.loads(raw)
        _validate_receipt_value(receipt)
    except (ValueError, TypeError, RecursionError) as exc:
        raise _conflict() from exc
    if not isinstance(receipt, dict) or not _sqlite_id(receipt.get("batch_id")):
        raise _conflict()
    return receipt


def _existing(conn, context: dict, target: dict, rows_sha256: str | None = None) -> dict | None:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name='attendance_elt_receipts'"
    ).fetchone()
    if not exists:
        return None
    row = conn.execute(
        "SELECT tenant_id,owner_user_id,request_sha256,receipt_json,rolled_back "
        "FROM attendance_elt_receipts WHERE run_id=?",
        (context["run_id"],),
    ).fetchone()
    if row is None:
        return None
    if row[:2] != (target["tenant_id"], target["owner_user_id"]) or row[4]:
        raise _conflict()
    receipt = _parse_receipt_json(row[3])
    if receipt.get("file_sha256") != context["file_sha256"] or (
        rows_sha256 is not None and row[2] != rows_sha256
    ):
        raise _conflict()
    _verify_bound_receipt(conn, receipt, target, context["run_id"], row[2])
    return receipt


def _verify_receipt_identity(
    receipt: dict, target: dict, run_id: str, request_sha256: str
) -> None:
    if (
        receipt.get("target_binding") != target
        or receipt.get("run_id") != run_id
        or receipt.get("request_sha256") != request_sha256
    ):
        raise _conflict()


def _verify_bound_receipt(
    conn, receipt: dict, target: dict, run_id: str, request_sha256: str
) -> None:
    _verify_receipt_identity(receipt, target, run_id, request_sha256)
    try:
        _verify_rows(conn, receipt)
    except (KeyError, TypeError, AttributeError) as exc:
        raise _conflict() from exc


def read_original_receipt(context: dict) -> dict | None:
    target = require_context_target(context)
    path = Path(target["db_path"])
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("BEGIN")
            return _existing(conn, context, target)
    except (sqlite3.Error, OSError) as exc:
        raise _target_unavailable() from exc


def read_rollback_receipt(context: dict) -> dict | None:
    """A positive atomic deletion receipt is evidence; absence never grants retry."""
    target = require_context_target(context)
    path = Path(target["db_path"])
    if not path.is_file():
        return None
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("BEGIN")
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='attendance_elt_receipts'"
            ).fetchone():
                return None
            row = conn.execute(
                "SELECT tenant_id,owner_user_id,request_sha256,receipt_json,rolled_back FROM attendance_elt_receipts WHERE run_id=?",
                (context["run_id"],),
            ).fetchone()
            if not row or row[4] != 1:
                return None
            receipt = _parse_receipt_json(row[3])
            _verify_receipt_identity(receipt, target, context["run_id"], row[2])
            if (
                row[:2] != (target["tenant_id"], target["owner_user_id"])
                or receipt.get("file_sha256") != context["file_sha256"]
                or conn.execute(
                    "SELECT owner_key FROM attendance_account_bindings WHERE tenant_id=? AND account_id=?",
                    (target["tenant_id"], target["owner_user_id"]),
                ).fetchone()
                != (target["owner_key"],)
            ):
                raise _conflict()
            try:
                created = {
                    (item["table"], item["id"])
                    for proof in receipt["row_receipts"]
                    for item in proof["entities"]
                    if item["created"]
                }
                for table, row_id in created:
                    if (
                        table not in TABLES
                        or not _sqlite_id(row_id)
                        or conn.execute(TABLE_SQL[table]["exists"], (row_id,)).fetchone()
                    ):
                        raise _conflict()
                if conn.execute(
                    "SELECT 1 FROM attendance_import_batches WHERE id=?", (receipt["batch_id"],)
                ).fetchone():
                    raise _conflict()
                for proof in receipt["row_receipts"]:
                    for item in proof["entities"]:
                        if (item["table"], item["id"]) not in created and _digest(
                            _image(conn, item["table"], item["id"])
                        ) != item["sha256"]:
                            raise _conflict()
            except (KeyError, TypeError, AttributeError) as exc:
                raise _conflict() from exc
            return receipt
    except (sqlite3.Error, OSError) as exc:
        raise _target_unavailable() from exc


def recorded_business_ids(context: dict, *, verified: bool = False) -> set[str]:
    """Observed rows block writes; only exact unchanged receipts justify skips."""
    target = context.get("attendance_target")
    if not isinstance(target, dict):
        return set()
    path = Path(target["db_path"])
    if not path.is_file():
        return set()
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("BEGIN")
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='attendance_elt_receipts'"
            ).fetchone():
                return set()
            result = set()
            for run_id, request_sha256, raw in conn.execute(
                "SELECT run_id,request_sha256,receipt_json FROM attendance_elt_receipts "
                "WHERE tenant_id=? AND owner_user_id=? AND rolled_back=0",
                (target["tenant_id"], target["owner_user_id"]),
            ):
                receipt = _parse_receipt_json(raw)
                if receipt.get("file_sha256") != context.get("file_sha256"):
                    continue
                proofs = receipt.get("row_receipts")
                if (
                    not isinstance(proofs, list)
                    or not proofs
                    or any(
                        not isinstance(proof, dict)
                        or not isinstance(proof.get("business_id"), str)
                        or not proof["business_id"].strip()
                        for proof in proofs
                    )
                ):
                    raise _conflict()
                if verified:
                    try:
                        _verify_bound_receipt(conn, receipt, target, run_id, request_sha256)
                    except EltConflict:
                        continue
                result.update(proof["business_id"] for proof in proofs)
            return result
    except (sqlite3.Error, OSError) as exc:
        raise _target_unavailable() from exc


def verified_business_ids(context: dict) -> set[str]:
    return recorded_business_ids(context, verified=True)


def persist_rows(rows: list[dict], context: dict) -> dict:
    from app.application.elt.attendance_pipeline import (
        _business_exists,
        _insert_daily,
        _insert_monthly,
    )

    target = require_context_target(context)
    path = Path(target["db_path"])
    path.parent.mkdir(parents=True, exist_ok=True)
    source = f"elt:{context['run_id']}:{context['file_sha256']}"
    rows_sha256 = _digest(rows)
    with closing(sqlite3.connect(path, timeout=30)) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("PRAGMA legacy_alter_table=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            _schema(conn)
            existing = _existing(conn, context, target, rows_sha256)
            if existing is not None:
                conn.rollback()
                return existing
            bind_attendance_owner(conn, target)
            receipts = []
            for row in rows:
                business_id = str(row.get("business_id") or "")
                name = str(row.get("employee_name") or "").strip()
                if not business_id or not name or row.get("validation_result"):
                    raise _conflict()
                scoped_id = scoped_business_id(target, business_id)
                if _business_exists(conn, scoped_id):
                    raise _conflict()
                entities = []
                if row.get("work_date") or row.get("work_month"):
                    table, writer = (
                        ("attendance_daily_records", _insert_daily)
                        if row.get("work_date")
                        else ("attendance_monthly_marks", _insert_monthly)
                    )
                    writer(conn, row, f"{source}:{business_id}", scoped_id)
                    row_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
                    conn.execute(
                        TABLE_SQL[table]["set_owner"],
                        (target["owner_key"], row_id),
                    )
                    entities.append(_entry(conn, table, row_id, created=True))
                department = str(row.get("department") or "")
                matches = conn.execute(
                    "SELECT id FROM attendance_employees WHERE employee_name=? AND department=? AND owner_user_id=?",
                    (name, department, target["owner_key"]),
                ).fetchall()
                if len(matches) > 1:
                    raise _conflict()
                if matches:
                    employee_id = matches[0][0]
                    image = _image(conn, "attendance_employees", employee_id)
                    if image.get("hrm_departed_at") or any(
                        row.get(key) and str(image.get(key) or "") != str(row[key])
                        for key in (
                            "employee_no",
                            "user_id",
                            "position",
                            "attendance_group",
                            "main_department",
                        )
                    ):
                        raise _conflict()
                else:
                    cursor = conn.execute(
                        "INSERT INTO attendance_employees (source_file,employee_name,department,main_department,attendance_group,employee_no,position,user_id,owner_user_id) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            source,
                            name,
                            department,
                            str(row.get("main_department") or department),
                            str(row.get("attendance_group") or ""),
                            str(row.get("employee_no") or ""),
                            str(row.get("position") or ""),
                            str(row.get("user_id") or ""),
                            target["owner_key"],
                        ),
                    )
                    employee_id = int(cursor.lastrowid)
                entities.append(
                    _entry(conn, "attendance_employees", employee_id, created=not matches)
                )
                if department:
                    matches = conn.execute(
                        "SELECT id FROM attendance_departments WHERE department=? AND owner_user_id=?",
                        (department, target["owner_key"]),
                    ).fetchall()
                    if len(matches) > 1:
                        raise _conflict()
                    if matches:
                        department_id = matches[0][0]
                        image = _image(conn, "attendance_departments", department_id)
                        if any(
                            row.get(key) and str(image.get(key) or "") != str(row[key])
                            for key in ("main_department", "attendance_group")
                        ):
                            raise _conflict()
                    else:
                        cursor = conn.execute(
                            "INSERT INTO attendance_departments (source_file,department,main_department,attendance_group,owner_user_id) VALUES (?,?,?,?,?)",
                            (
                                source,
                                department,
                                str(row.get("main_department") or department),
                                str(row.get("attendance_group") or ""),
                                target["owner_key"],
                            ),
                        )
                        department_id = int(cursor.lastrowid)
                    entities.append(
                        _entry(conn, "attendance_departments", department_id, created=not matches)
                    )
                receipts.append(
                    {
                        "business_id": business_id,
                        "source_row": row.get("source_row"),
                        "entities": entities,
                    }
                )
            committed_at = datetime.now(UTC).isoformat()
            batch = conn.execute(
                "INSERT INTO attendance_import_batches (source_file,month_label,rows_in,rows_written,imported_at) VALUES (?,?,?,?,?)",
                (source, "", len(rows), len(rows), committed_at),
            )
            batch_id = int(batch.lastrowid)
            receipt = {
                "target_binding": target,
                "source_file": source,
                "db_path": str(path),
                "batch_id": batch_id,
                "batch_sha256": _digest(_image(conn, "attendance_import_batches", batch_id)),
                "committed_at": committed_at,
                "file_sha256": context["file_sha256"],
                "source_name": context.get("file_name"),
                "run_id": context["run_id"],
                "row_receipts": receipts,
                "request_sha256": rows_sha256,
                "executed": len(rows),
                "skipped": 0,
                "error_rows": 0,
                "product_rows": 0,
                "customer_rows": 0,
                "rollback_scope": {"version": 2},
            }
            conn.execute(
                "INSERT INTO attendance_elt_receipts (run_id,tenant_id,owner_user_id,request_sha256,receipt_json) VALUES (?,?,?,?,?)",
                (
                    context["run_id"],
                    target["tenant_id"],
                    target["owner_user_id"],
                    rows_sha256,
                    _json(receipt),
                ),
            )
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise _conflict()
            conn.commit()
            return receipt
        except Exception:
            conn.rollback()
            raise


def rollback_rows(context: dict, receipt: dict) -> int:
    target = require_context_target(context)
    path = Path(target["db_path"])
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=30)) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("BEGIN IMMEDIATE")
        try:
            saved = _existing(conn, context, target)
            if saved is None or not matches_original_receipt(receipt, saved):
                raise _conflict()
            created = {
                (item["table"], item["id"])
                for row in saved["row_receipts"]
                for item in row["entities"]
                if item["created"]
            }
            # A later batch that reuses a roster row has an independent receipt.
            for (raw,) in conn.execute(
                "SELECT receipt_json FROM attendance_elt_receipts WHERE run_id<>? AND rolled_back=0",
                (context["run_id"],),
            ):
                other = json.loads(raw)
                if any(
                    (item["table"], item["id"]) in created
                    for row in other["row_receipts"]
                    for item in row["entities"]
                ):
                    raise _conflict()
            # Pre-existing manual/legacy daily rows may reference names, not IDs.
            for row in saved["row_receipts"]:
                for item in row["entities"]:
                    if item["table"] != "attendance_employees" or not item["created"]:
                        continue
                    name = _image(conn, item["table"], item["id"])["employee_name"]
                    for table in ("attendance_daily_records", "attendance_monthly_marks"):
                        ids = conn.execute(
                            TABLE_SQL[table]["owner"],
                            (name, target["owner_key"]),
                        ).fetchall()
                        if any((table, row_id) not in created for (row_id,) in ids):
                            raise _conflict()
            for table, row_id in created:
                if (
                    table == "attendance_employees"
                    and conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE name='attendance_employee_order'"
                    ).fetchone()
                    and conn.execute(
                        "SELECT 1 FROM attendance_employee_order WHERE employee_id=? AND owner_user_id=?",
                        (row_id, target["owner_key"]),
                    ).fetchone()
                ):
                    raise _conflict()
                if table == "attendance_departments":
                    department = _image(conn, table, row_id)["department"]
                    ids = conn.execute(
                        "SELECT id FROM attendance_employees WHERE department=? AND owner_user_id=?",
                        (department, target["owner_key"]),
                    ).fetchall()
                    if any(
                        ("attendance_employees", employee_id) not in created
                        for (employee_id,) in ids
                    ):
                        raise _conflict()
            for table in (
                "attendance_daily_records",
                "attendance_monthly_marks",
                "attendance_employees",
                "attendance_departments",
            ):
                for item_table, row_id in created:
                    if item_table == table:
                        conn.execute(
                            TABLE_SQL[table]["delete_owned"],
                            (row_id, target["owner_key"]),
                        )
            conn.execute(
                "UPDATE attendance_elt_receipts SET rolled_back=1 WHERE run_id=?",
                (context["run_id"],),
            )
            conn.execute(
                "DELETE FROM attendance_import_batches WHERE id=? AND source_file=?",
                (saved["batch_id"], saved["source_file"]),
            )
            conn.commit()
            return len(created)
        except EltConflict as exc:
            conn.rollback()
            raise AttendanceRollbackConflict(exc.code, str(exc)) from exc
        except Exception:
            conn.rollback()
            raise


def finish_output(receipt: dict, rows: list[dict], context: dict) -> dict:
    from app.application.elt.attendance_pipeline import _committed_rows, _write_output

    target = receipt["target_binding"]
    path = Path(target["db_path"])
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("BEGIN")
            original = _existing(conn, context, target, _digest(rows))
            if original != receipt or len(rows) != receipt["executed"]:
                raise _conflict()
            materialized = []
            for row, proof in zip(rows, receipt["row_receipts"], strict=True):
                if proof.get("business_id") != row.get("business_id"):
                    raise _conflict()
                employee = next(
                    item for item in proof["entities"] if item["table"] == "attendance_employees"
                )
                image = _image(conn, "attendance_employees", employee["id"])
                materialized.append(
                    {
                        **row,
                        **{
                            key: image[key]
                            for key in (
                                "employee_name",
                                "employee_no",
                                "department",
                                "main_department",
                                "attendance_group",
                                "position",
                                "user_id",
                            )
                        },
                        "business_id": scoped_business_id(target, str(row["business_id"])),
                    }
                )
            output_rows = _committed_rows(path, materialized, connection=conn)
    except (sqlite3.Error, OSError) as exc:
        raise _target_unavailable() from exc
    output = _write_output(context["run_id"], output_rows, unique=True)
    return {
        **receipt,
        "output_path": str(output),
        "file_name": output.name,
        "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
        "size": output.stat().st_size,
        "download_url": f"/api/elt/runs/{context['run_id']}/download",
    }
