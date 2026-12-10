"""The installed attendance target captured by an explicit ELT preview."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from app.application.elt.errors import EltConflict
from app.db.models.user import User
from app.mod_sdk.attendance_account_binding import resolve_attendance_owner

TARGET_KEY = "attendance_target"
MOD_ID = "attendance-industry"


def changed() -> EltConflict:
    return EltConflict(
        "ELT_ATTENDANCE_TARGET_CHANGED", "考勤正式目标或账号归属已变化，请重新预演并确认"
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
    # Freeze actual installed backend source as well as its declared release.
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

    # ELT runs may live in an active Mod database. Only the original host
    # account authority can bind that run to a stable person and tenant.
    del db
    target = installed_target()
    path = Path(target["db_path"])
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            for table in ("attendance_employees", "attendance_departments"):
                columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
                if (
                    columns
                    and "owner_user_id" not in columns
                    and conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                ):
                    raise EltConflict(
                        "ELT_ATTENDANCE_TARGET_OWNERSHIP_UNVERIFIED",
                        "正式考勤库仍有未核对归属的历史名册，请先在正式模块核对归属",
                    )
    with get_host_db() as host_db:
        user = (
            host_db.query(User)
            .filter(User.id == owner_user_id, User.tenant_id == tenant_id, User.is_active.is_(True))
            .populate_existing()
            .first()
        )
        if user is None:
            raise changed()
        owner = resolve_attendance_owner(Path(target["db_path"]), user)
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
