"""Desktop schema compatibility for persisted tenant RBAC state."""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine

from app.db.db_base import Base
from app.db.models.tenant import Tenant
from app.db.models.tenant_invitation import TenantInvitation


def ensure_tenant_rbac_schema(engine: Engine) -> None:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    if "tenants" not in tables:
        Base.metadata.create_all(
            engine, tables=[Base.metadata.tables[Tenant.__tablename__]], checkfirst=True
        )
    elif "owner_user_id" not in {column["name"] for column in inspector.get_columns("tenants")}:
        with engine.begin() as connection:
            connection.execute(text("ALTER TABLE tenants ADD COLUMN owner_user_id INTEGER"))
    with engine.begin() as connection:
        connection.execute(
            text("CREATE INDEX IF NOT EXISTS ix_tenants_owner_user_id ON tenants (owner_user_id)")
        )
    Base.metadata.create_all(
        engine, tables=[Base.metadata.tables[TenantInvitation.__tablename__]], checkfirst=True
    )

    with engine.begin() as connection:
        ensure_invitation_revocation_column(connection)


def ensure_invitation_revocation_column(connection: Connection) -> None:
    table = TenantInvitation.__tablename__
    inspector = inspect(connection)
    if not inspector.has_table(table):
        # A previously stamped host can start without this feature table.
        TenantInvitation.__table__.create(connection, checkfirst=True)
        return
    columns = {c["name"] for c in inspector.get_columns(table)}
    if "revoked_at" not in columns:
        connection.execute(text("ALTER TABLE tenant_invitations ADD COLUMN revoked_at TIMESTAMP"))
