"""Approval flow keys remain reserved by soft-deleted history."""

import json
from contextlib import contextmanager
from datetime import datetime
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.application.approval_workspace.flow_catalog import FlowCatalog
from app.application.approval_workspace.repository import ApprovalRepository
from app.db.db_base import Base
from app.db.models import User
from app.db.models.approval import ApprovalFlow, ApprovalFlowNode


@pytest.mark.parametrize("deleted", [False, True])
def test_duplicate_flow_key_preserves_history(tmp_path, deleted):
    engine = create_engine(f"sqlite:///{tmp_path / 'flow-key.sqlite3'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(id=7, username="policy-owner", password="test", tenant_id=1))
        db.commit()

    @contextmanager
    def session():
        with Session(engine) as db:
            yield db

    audit = Mock()
    catalog = FlowCatalog(
        ApprovalRepository(session), audit, ApprovalFlow, ApprovalFlowNode, datetime.now
    )
    body = {"flow": {"flow_key": "sample", "flow_name": "Sample"}, "nodes": [{"approver_ids": [7]}]}
    try:
        created = catalog.create_flow(body, 7)
        flow_id = created["data"]["id"]
        if deleted:
            assert catalog.delete_flow(flow_id, 7)["success"]
        audit.reset_mock()

        conflict = catalog.create_flow(body, 7)
        assert conflict.status_code == 409
        assert "未占用" in json.loads(conflict.body)["message"]
        audit.assert_not_called()
        other = {"flow": {"flow_key": "other", "flow_name": "Other"}, "nodes": body["nodes"]}
        assert catalog.create_flow(other, 7)["success"]
        with Session(engine) as db:
            original = db.get(ApprovalFlow, flow_id)
            assert original.is_deleted is deleted
            assert original.is_active is not deleted
            assert db.query(ApprovalFlow).count() == 2
            assert db.query(ApprovalFlowNode).filter_by(flow_id=flow_id).count() == 1
    finally:
        engine.dispose()

def test_concurrent_flow_key_conflict_preserves_winner(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'flow-key-race.sqlite3'}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(id=7, username="policy-owner", password="test", tenant_id=1))
        db.commit()

    audit = Mock()
    body = {"flow": {"flow_key": "same", "flow_name": "Sample"}, "nodes": [{"approver_ids": [7]}]}
    winner = []
    first = True

    @contextmanager
    def session():
        nonlocal first
        with Session(engine) as db:
            if first:
                first = False

                def create_winner(*_args):
                    winner.append(catalog.create_flow(body, 7))

                event.listen(db, "before_flush", create_winner, once=True)
            yield db

    catalog = FlowCatalog(
        ApprovalRepository(session), audit, ApprovalFlow, ApprovalFlowNode, datetime.now
    )
    try:
        conflict = catalog.create_flow(body, 7)
        assert conflict.status_code == 409
        assert "未占用" in json.loads(conflict.body)["message"]
        assert len(winner) == 1 and winner[0]["success"]
        audit.assert_called_once()
        with Session(engine) as db:
            original = db.query(ApprovalFlow).one()
            assert original.id == winner[0]["data"]["id"]
            assert original.flow_key == "same"
            assert db.query(ApprovalFlowNode).filter_by(flow_id=original.id).count() == 1
    finally:
        engine.dispose()
