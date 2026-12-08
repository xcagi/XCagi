"""Bounded relationship loading for the existing approval list projection."""
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker, with_loader_criteria

from app.application.approval_workspace.presentation import request_to_dict
from app.application.approval_workspace.queries import ApprovalQueries
from app.application.approval_workspace.repository import ApprovalRepository
from app.db.db_base import Base
from app.db.models import User
from app.db.models.approval import ApprovalFlow, ApprovalFlowNode, ApprovalRequest


@pytest.fixture(scope="module")
def approval_pages(tmp_path_factory):
    engine = create_engine(
        f"sqlite:///{tmp_path_factory.mktemp('approval-pages') / 'requests.db'}"
    )
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)
    with sessions.begin() as db:
        db.add(User(id=41, username="approval-page", password="test", tenant_id=1))
        db.add_all(
            ApprovalFlow(id=i, flow_key=f"page-{i}", flow_name=f"Flow {i}")
            for i in range(1, 502)
        )
        db.flush()
        db.add_all(
            ApprovalFlowNode(
                id=i, flow_id=i, node_name=f"Node {i}", node_order=1,
                approver_type="user", approver_ids="[41]" if i % 2 else "[42]",
            )
            for i in range(1, 502)
        )
        db.flush()
        for i in range(1, 551):
            distinct = i <= 500
            db.add(
                ApprovalRequest(
                    id=i, tenant_id=1 if distinct else 2, request_no=f"APR-page-{i}",
                    flow_id=i if distinct else 501,
                    current_node_id=i if distinct else (501 if i % 2 else None),
                    applicant_id=41, title=f"Request {i}", business_type="general",
                    status="pending", created_at=datetime(2025, 1, 1) + timedelta(seconds=i),
                )
            )
    try:
        yield engine, sessions
    finally:
        engine.dispose()


def _read(approval_pages, tenant, page_size, *, page=1, approver=None):
    engine, sessions = approval_pages
    statements = []

    def count(_conn, _cursor, statement, *_args):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    @contextmanager
    def scoped_session():
        with sessions() as db:
            # Explicit scope for this isolated test; production scope is unchanged.
            @event.listens_for(db, "do_orm_execute")
            def scope(execute_state):
                if execute_state.is_select and not execute_state.is_relationship_load:
                    execute_state.statement = execute_state.statement.options(
                        with_loader_criteria(ApprovalRequest, ApprovalRequest.tenant_id == tenant)
                    )
            yield db

    access = SimpleNamespace(
        is_workflow=lambda _req: False,
        node_reviewer=lambda node, actor: str(actor) in (node.approver_ids or ""),
    )
    query = ApprovalQueries(
        ApprovalRepository(scoped_session),
        access,
        lambda req, **kwargs: request_to_dict(req, is_workflow=access.is_workflow, **kwargs),
        lambda _request_no: pytest.fail("ordinary approval must not query workflow runtime"),
        lambda _db: [],
        lambda: [],
        (RuntimeError,),
    )
    event.listen(engine, "before_cursor_execute", count)
    try:
        response = query.list_requests(approver, None, "pending", "general", page, page_size)
    finally:
        event.remove(engine, "before_cursor_execute", count)
    assert response["success"] is True
    assert len(statements) <= 4, statements
    return response


@pytest.mark.parametrize("size", [50, 200, 500])
def test_distinct_relations_use_bounded_selects(approval_pages, size):
    response = _read(approval_pages, 1, size)
    assert response["pagination"] == {
        "page": 1, "page_size": size, "total": 500, "returned": size,
    }
    assert [row["id"] for row in response["data"]] == list(range(500, 500 - size, -1))
    for row in response["data"]:
        assert row["flow_name"] == f"Flow {row['id']}"
        assert row["current_node_name"] == f"Node {row['id']}"
        assert row["current_approvers"] == ([41] if row["id"] % 2 else [42])


def test_shared_relations_null_node_and_scope(approval_pages):
    response = _read(approval_pages, 2, 50)
    assert response["pagination"]["total"] == 50
    assert all(row["tenant_id"] == 2 and row["flow_name"] == "Flow 501" for row in response["data"])
    assert sum(row["current_node_name"] is None for row in response["data"]) == 25
    assert all(row["current_approvers"] == [] for row in response["data"] if row["id"] % 2 == 0)


def test_page_order_and_reviewer_filter(approval_pages):
    response = _read(approval_pages, 1, 50, page=2, approver=41)
    assert response["pagination"]["total"] == 500
    assert response["pagination"]["returned"] == 25
    assert [row["id"] for row in response["data"]] == list(range(449, 400, -2))


def test_empty_page(approval_pages):
    response = _read(approval_pages, 1, 50, page=11)
    assert response["pagination"]["total"] == 500
    assert response["data"] == []
