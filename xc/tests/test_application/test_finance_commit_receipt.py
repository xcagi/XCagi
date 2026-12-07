"""Finance receipt commit boundary, using the real model and unit of work."""
from decimal import Decimal
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.application.finance_app_service import FinanceAppService
from app.db import session as sessions
from app.db.models.finance import FinancialTransaction
from app.domain.context.current_request import owned_tenant_scope
from app.neuro_bus import application_neuro_bridge as bridge


@pytest.mark.parametrize("update", [False, True])
@pytest.mark.parametrize(
    "fault,stored,success,unknown,event_status",
    [
        ("normal", True, True, False, "queued"),
        ("refresh", False, False, False, None),
        ("commit", False, False, True, None),
        ("commit_reply", True, False, True, None),
        ("postcommit_read", True, True, False, "queued"),
        ("event_error", True, True, False, "unconfirmed"),
        ("event_declined", True, True, False, "unconfirmed"),
    ],
)
def test_finance_commit_receipt(tmp_path, monkeypatch, update, fault, stored, success,
                                unknown, event_status):
    engine = create_engine(f"sqlite:///{tmp_path / 'finance.db'}")
    FinancialTransaction.__table__.create(engine)
    commits = []

    class FaultSession(Session):
        committed = False

        def refresh(self, *args, **kwargs):
            if fault == "refresh" or (fault == "postcommit_read" and self.committed):
                raise OSError("refresh unavailable")
            return super().refresh(*args, **kwargs)

        def commit(self):
            commits.append(True)
            if fault == "commit":
                raise OSError("commit unavailable")
            super().commit()
            self.committed = True
            if fault == "commit_reply":
                raise OSError("lost commit reply")

    monkeypatch.setattr(sessions, "SessionLocal", lambda: FaultSession(engine))
    publisher = Mock(return_value=fault != "event_declined")
    if fault == "event_error":
        publisher.side_effect = OSError("bus unavailable")
    monkeypatch.setattr(bridge, "neuro_notify_transaction_changed", publisher)
    service = FinanceAppService()
    try:
        with owned_tenant_scope(7):
            if update:
                with Session(engine) as db:
                    txn = FinancialTransaction(
                        tenant_id=7, transaction_type="receipt", amount=100, status="draft"
                    )
                    db.add(txn)
                    db.flush()
                    txn_id = txn.id
                    db.commit()
                response = service.update_transaction(txn_id, {"amount": "125"})
            else:
                response = service.create_transaction(
                    {"transaction_type": "receipt", "amount": "100"}
                )
            assert response["success"] is success
            assert response.get("reconciliation_required", False) is unknown
            assert len(commits) == (0 if fault == "refresh" else 1)
            if unknown:
                assert response["outcome"] == "unknown"
                assert response["retryable"] is False
                assert response["candidate_transaction_id"] > 0
                assert "data" not in response
            if success:
                assert response["event_delivery"]["status"] == event_status
                publisher.assert_called_once()
            else:
                publisher.assert_not_called()
            with Session(engine) as reader:
                rows = reader.query(FinancialTransaction).all()
                if update:
                    assert len(rows) == 1
                    assert rows[0].amount == Decimal("125" if stored else "100")
                else:
                    assert len(rows) == int(stored)
                if success:
                    assert rows[0].to_dict() == response["data"]
        with owned_tenant_scope(8), Session(engine) as other:
            assert other.query(FinancialTransaction).count() == 0
    finally:
        engine.dispose()
