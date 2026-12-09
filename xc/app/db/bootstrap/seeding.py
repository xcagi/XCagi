"""Initial administrator and incremental RBAC data, independent of table creation."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from logging import Logger
from typing import cast

from sqlalchemy.engine import Connection, Engine

from app.db.bootstrap.orm_tables import _serialized_schema_bind


@contextmanager
def _seed_transaction(real_engine: Engine | Connection) -> Iterator[Connection]:
    """Serialize default seeds before reading their existence.

    Separate read-then-insert transactions can both see an empty RBAC table,
    then race to insert identical unique permissions. Holding BEGIN IMMEDIATE
    through the read and the whole seed makes concurrent startup idempotent.
    PostgreSQL shares the original schema advisory lock and bounded wait.
    """
    if isinstance(real_engine, Connection):
        # The schema bootstrap owns this transaction and its advisory lock.
        yield real_engine
        return
    if real_engine.dialect.name == "postgresql":
        with _serialized_schema_bind(real_engine) as bind:
            yield cast(Connection, bind)
        return
    with real_engine.begin() as conn:
        if real_engine.dialect.name == "sqlite" and real_engine.url.database not in (
            None,
            ":memory:",
        ):
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield conn


def seed_admin(
    real_engine: Engine,
    *,
    environment: Mapping[str, str],
    logger: Logger,
    prepare_profile: Callable[[Engine], None],
) -> None:
    from sqlalchemy import DateTime, bindparam, text

    from app.utils.security.password_hash import generate_password_hash
    from app.utils.time import utc_now_naive

    with real_engine.connect() as conn:
        n = conn.execute(text("SELECT COUNT(*) FROM users")).scalar()
    if int(n or 0) != 0:
        return
    username = (environment.get("ADMIN_USERNAME") or "admin").strip()
    password = (environment.get("ADMIN_PASSWORD") or "").strip()
    display_name = (environment.get("ADMIN_DISPLAY_NAME") or "管理员").strip() or "管理员"
    if not username or not password:
        logger.warning("auth bootstrap: users 为空但未配置 ADMIN_USERNAME/ADMIN_PASSWORD，跳过种子")
        return
    if real_engine.dialect.name == "postgresql":
        prepare_profile(real_engine)
    hp = generate_password_hash(password)
    with _seed_transaction(real_engine) as conn:
        # Another process may have seeded the account after our fast-path read.
        if int(conn.execute(text("SELECT COUNT(*) FROM users")).scalar() or 0) != 0:
            return
        conn.execute(
            text(
                "\n                INSERT INTO users (\n                    username, password, display_name, email, role,\n                    is_active, mfa_enabled, tier, industry_id, created_at,\n                    failed_login_attempts, email_verified\n                )\n                VALUES (\n                    :username, :password, :display_name, :email, 'admin',\n                    TRUE, FALSE, 'admin', :industry_id, :now,\n                    0, FALSE\n                )\n                "
            ).bindparams(bindparam("now", type_=DateTime())),
            {
                "username": username,
                "password": hp,
                "display_name": display_name,
                "email": f"{username}@local",
                "industry_id": "通用",
                "now": utc_now_naive(),
            },
        )
    logger.info("已写入初始管理员账户（username=%s）", username)


def seed_rbac(real_engine: Engine | Connection, *, logger: Logger) -> None:
    from sqlalchemy import inspect
    from sqlalchemy.orm import sessionmaker

    from app.db.models.permission import DEFAULT_PERMISSIONS, DEFAULT_ROLES, Permission, Role

    table_names = set(inspect(real_engine).get_table_names() or [])
    if not {"permissions", "roles", "role_permissions"}.issubset(table_names):
        return
    SessionLocal = sessionmaker(bind=real_engine)
    with _seed_transaction(real_engine) as conn, SessionLocal(bind=conn) as session:
        perm_by_code = {perm.code: perm for perm in session.query(Permission).all()}
        for row in DEFAULT_PERMISSIONS:
            perm = perm_by_code.get(row["code"])
            if perm is None:
                perm = Permission(
                    name=row["name"],
                    code=row["code"],
                    description=row.get("description", ""),
                    module=row.get("module", ""),
                )
                session.add(perm)
                perm_by_code[row["code"]] = perm
        session.flush()
        role_by_name = {role.name: role for role in session.query(Role).all()}
        for role_row in DEFAULT_ROLES:
            role = role_by_name.get(role_row["name"])
            if role is None:
                role = Role(
                    name=role_row["name"],
                    description=role_row.get("description", ""),
                    is_system=True,
                )
                session.add(role)
                role_by_name[role.name] = role
            if not role.is_system:
                continue
            assigned = {permission.code for permission in role.permissions}
            for code in role_row.get("permissions", []):
                perm = perm_by_code.get(code)
                if perm is not None and code not in assigned:
                    role.permissions.append(perm)
                    assigned.add(code)
        session.flush()
    logger.info("%s RBAC 默认权限/角色已增量同步", real_engine.dialect.name)
