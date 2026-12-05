"""Public entity references must resolve in the same tenant on both supported databases."""

import pytest
from sqlalchemy.orm import sessionmaker

from app.application.enterprise_cognition.projection import ProjectionService
from app.db import Base
from app.db.models import AgentTaskRecord, AiEmployeeProfile, SalesOrder, User
from app.domain.enterprise_cognition.catalog import definition_for
from app.infrastructure.auth.enterprise_scope import SourceScope
from app.infrastructure.enterprise_cognition_sources import AuthorityReader
from app.infrastructure.tenant_scope import tenant_scope
from tests.test_db.test_agent_schema_concurrency import schema_engines as schema_engines


def test_listed_entity_ids_resolve_against_typed_authority_columns(schema_engines):
    engine, reading_engine = schema_engines
    Base.metadata.create_all(engine)
    writes = sessionmaker(engine)
    sessions = sessionmaker(reading_engine)
    permissions = {"tool.sales.query", "employee.list"}
    reader = AuthorityReader(sessions, lambda _: permissions, sessions)
    projections = ProjectionService(sessions, reader)
    scope = SourceScope(11, "1")
    with writes.begin() as db:
        db.add_all(
            [
                User(id=1, username="owner", password="hash", tenant_id=11),
                SalesOrder(id=101, tenant_id=11, order_no="LOCAL", state="confirmed"),
                SalesOrder(id=102, tenant_id=12, order_no="FOREIGN", state="confirmed"),
                AiEmployeeProfile(
                    employee_id="profile:销售/0007", mod_id="sales", user_id=4, owner_user_id=1
                ),
                AgentTaskRecord(
                    task_id="0007",
                    user_id="1",
                    tenant_id="11",
                    title="Read",
                    status="running",
                    created_at="2026-11-21",
                    updated_at="2026-11-21",
                ),
            ]
        )
    with tenant_scope(11), sessions() as db:
        for kind, identity in (
            ("order", "101"),
            ("employee", "profile:销售/0007"),
            ("task", "0007"),
        ):
            definition = definition_for(kind)
            refs = projections.list_refs(kind, tenant_id=11, actor_id="1")["refs"]
            assert refs == [{"entity_type": kind, "entity_id": identity}]
            public_id = refs[0]["entity_id"]
            assert reader.visible(db, definition, scope, public_id)
            state = reader.read(db, definition, scope, public_id)["state"]
            assert str(state[definition.id_field]) == identity
            observed = projections.get(kind, public_id, tenant_id=11, actor_id="1")
            assert observed["freshness"] == "fresh" and observed["entity_id"] == identity
        order = definition_for("order")
        assert reader.read(db, order, scope, 101)["state"]["order_no"] == "LOCAL"
        assert projections.get("order", "000101", tenant_id=11, actor_id="1")["entity_id"] == "101"
        for invalid in ("broken", "１０１", "-1", "1.0", True, "9" * 160, "102"):
            assert not reader.visible(db, order, scope, invalid)
            assert reader.read(db, order, scope, invalid) is None
        assert reader.read(db, definition_for("task"), scope, "7") is None
        with pytest.raises(ValueError, match="enterprise_entity_id_invalid"):
            projections.get("order", "bad", tenant_id=11, actor_id="1")
        assert projections.get("order", "102", tenant_id=11, actor_id="1")["freshness"] == "unknown"
