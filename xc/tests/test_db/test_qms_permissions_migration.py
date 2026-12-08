"""Upgrade an existing RBAC catalog through Alembic; keep tenant-specific choices."""

from pathlib import Path

import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from app.db.models.permission import Permission, Role, role_permissions

ROOT = Path(__file__).resolve().parents[2]
PRIOR = "2026_12_09_mes_work_reports"
REVISION = "2026_12_09_qms_permissions"


def test_qms_grants_on_existing_database(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'existing.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config()
    config.set_main_option("script_location", str(ROOT / "alembic"))
    engine = sa.create_engine(url)
    with engine.begin() as db:
        for table in (Permission.__table__, Role.__table__, role_permissions):
            table.create(db)
        db.execute(
            Permission.__table__.insert(),
            {"id": 1, "code": "qms.view", "name": "原名称", "module": "qms"},
        )
        db.execute(
            Role.__table__.insert(),
            [
                {"id": 1, "name": "admin", "is_system": True},
                {"id": 2, "name": "viewer", "is_system": True},
                {"id": 3, "name": "tenant:1:inspector", "is_system": False},
            ],
        )
        db.execute(role_permissions.insert(), {"role_id": 3, "permission_id": 1})

    def check_grants(expected):
        with engine.connect() as db:
            rows = db.execute(
                sa.select(role_permissions.c.role_id, Permission.code)
                .join(Permission, role_permissions.c.permission_id == Permission.id)
            ).all()
            assert sorted(rows) == sorted(expected)
            assert db.scalar(sa.select(Permission.name).where(Permission.code == "qms.view")) == "原名称"
            assert db.scalar(sa.select(sa.func.count()).select_from(Permission)) == 2

    original = [(3, "qms.view")]
    default_grants = [(1, "qms.view"), (1, "qms.edit")]
    command.stamp(config, PRIOR)
    command.upgrade(config, REVISION)
    check_grants(original + default_grants)
    command.downgrade(config, PRIOR)
    check_grants(original + default_grants)
    command.upgrade(config, REVISION)
    check_grants(original + default_grants)

    # An administrator can replace a built-in role with a custom one of the same name.
    with engine.begin() as db:
        db.execute(Role.__table__.update().where(Role.id == 1).values(is_system=False))
        db.execute(role_permissions.delete().where(role_permissions.c.role_id == 1))
    command.downgrade(config, PRIOR)
    command.upgrade(config, REVISION)
    check_grants(original)
    engine.dispose()
