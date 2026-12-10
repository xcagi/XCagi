"""Authenticated access to the shared personnel roster and its HRM change journal."""

import logging
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass

from fastapi import HTTPException

from app.application.tenant_rbac_policy import owner_permission_for_user
from app.infrastructure.auth.dependencies import get_logged_in_user
from app.mod_sdk.attendance_account_binding import resolve_attendance_owner
from app.mod_sdk.attendance_owner_schema import migrate_owner_column
from app.mod_sdk.attendance_roster import ensure_roster_schema
from app.mod_sdk.private_sqlite import resolve_mod_private_sqlite_path
from app.mod_sdk.runtime_frontend import authorized_install

HRM_WORKSPACE_API_VERSION = 1
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HrmActor:
    owner: str
    user_id: int
    can_manage: bool


def hrm_actor(request, *, write=False) -> HrmActor:
    user = get_logged_in_user(request)
    authorized_install(request, "xcagi-hrm")
    username = resolve_attendance_owner(resolve_mod_private_sqlite_path("taiyangniao_pro.db"), user)
    if not username or not user.tenant_id or not user.id:
        raise HTTPException(403, "请使用已绑定企业的账号访问人事档案")
    actor = HrmActor(username, user.id, owner_permission_for_user(user))
    if write and not actor.can_manage:
        raise HTTPException(403, "人事变更需由企业所有者确认")
    return actor


def _initialize(conn, path):
    ensure_roster_schema(conn)
    migrate_owner_column(path)
    conn.execute("BEGIN IMMEDIATE")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS hrm_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_user_id TEXT NOT NULL,
            employee_id INTEGER NOT NULL REFERENCES attendance_employees(id),
            actor_id INTEGER NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL CHECK(action IN ('onboard','transfer','offboard')),
            reason TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            request_id TEXT NOT NULL,
            payload_digest TEXT NOT NULL,
            before_json TEXT,
            after_json TEXT NOT NULL,
            UNIQUE(owner_user_id, request_id)
        )"""
    )
    # Legacy imports and attendance CRUD also write this database, sometimes with foreign keys off.
    conn.execute(
        """CREATE TRIGGER IF NOT EXISTS hrm_preserve_employee BEFORE DELETE ON attendance_employees
           WHEN EXISTS (SELECT 1 FROM hrm_changes c WHERE c.employee_id=OLD.id)
           BEGIN SELECT RAISE(ABORT,'hrm_employee_has_history'); END"""
    )
    conn.execute(
        """CREATE TRIGGER IF NOT EXISTS hrm_preserve_archive BEFORE UPDATE ON attendance_employees
           WHEN OLD.hrm_departed_at IS NOT NULL
           BEGIN SELECT RAISE(ABORT,'hrm_employee_archived'); END"""
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_hrm_changes_person "
        "ON hrm_changes(owner_user_id,employee_id,id)"
    )
    conn.commit()


@contextmanager
def roster_session(*, write=False):
    path = resolve_mod_private_sqlite_path("taiyangniao_pro.db")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with closing(sqlite3.connect(path, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='index' AND name='ix_hrm_changes_person'"
            ).fetchone():
                _initialize(conn, path)
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            with conn:
                yield conn
    except sqlite3.IntegrityError:
        raise HTTPException(409, "人员记录冲突，请刷新后核对档案") from None
    except sqlite3.Error:
        logger.exception("HRM roster transaction failed")
        raise HTTPException(503, "人事数据暂时不可用，请稍后重试") from None
