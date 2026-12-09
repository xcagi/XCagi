"""Trial provisioning uses one host transaction across concurrent initializers."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.application import tenant_subscription_app_service as service
from app.db.models import Tenant, User


@pytest.fixture
def provision_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'trial.db'}", connect_args={"timeout": 10})

    @event.listens_for(engine, "connect")
    def configure(connection, _record):
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")

    User.__table__.create(engine)
    Tenant.__table__.create(engine)
    factory = sessionmaker(bind=engine, autoflush=False)

    @contextmanager
    def scope():
        with factory() as db:
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    monkeypatch.setattr(service, "get_db", scope)
    notices = []
    monkeypatch.setattr(
        "app.neuro_bus.application_neuro_bridge.neuro_notify_tenant_changed",
        lambda action, **kwargs: notices.append((action, kwargs["tenant_id"])),
    )
    with scope() as db:
        db.add_all(
            [
                User(id=1, username="first", password="fixture"),
                User(id=2, username="second", password="fixture"),
                User(id=3, username="third", password="fixture", tenant_id=999),
            ]
        )
    try:
        yield engine, factory, notices
    finally:
        engine.dispose()


@pytest.mark.parametrize("workers", [2, 8])
def test_concurrent_same_account_has_one_binding(provision_db, workers):
    _, factory, notices = provision_db
    barrier = Barrier(workers)

    def initialize(_):
        barrier.wait(timeout=10)
        return service.provision_trial_for_user(user_id=1, username="same")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(initialize, range(workers)))
    with factory() as db:
        assert results[0] is not None
        assert set(results) == {db.get(User, 1).tenant_id}
        assert [row.id for row in db.scalars(select(Tenant))] == [results[0]]
    assert notices == [("created", str(results[0]))]


def test_concurrent_distinct_accounts_keep_distinct_slug_bindings(provision_db):
    _, factory, notices = provision_db
    barrier = Barrier(2)

    def initialize(uid):
        barrier.wait(timeout=10)
        return service.provision_trial_for_user(user_id=uid, username="same")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(initialize, [1, 2]))
    with factory() as db:
        assert None not in results
        assert len(set(results)) == 2
        assert [db.get(User, uid).tenant_id for uid in (1, 2)] == results
        assert {row.code for row in db.scalars(select(Tenant))} == {"same", "same-1"}
    assert len(notices) == 2


def test_missing_user_and_legacy_dangling_binding(provision_db):
    _, factory, notices = provision_db
    assert service.provision_trial_for_user(user_id=99, username="missing") is None
    tid = service.provision_trial_for_user(user_id=3, username="same")
    assert tid is not None
    assert service.provision_trial_for_user(user_id=3, username="renamed") == tid
    with factory() as db:
        assert db.get(User, 3).tenant_id == tid
        assert [row.id for row in db.scalars(select(Tenant))] == [tid]
    assert notices == [("created", str(tid))]


def test_binding_write_failure_rolls_back_new_tenant(provision_db):
    engine, factory, notices = provision_db

    def fail(_conn, _cursor, statement, _params, _context, _many):
        if statement.startswith("UPDATE users"):
            raise RuntimeError("injected binding write failure")

    event.listen(engine, "before_cursor_execute", fail)
    try:
        with pytest.raises(RuntimeError, match="injected binding write failure"):
            service.provision_trial_for_user(user_id=1, username="same")
    finally:
        event.remove(engine, "before_cursor_execute", fail)
    with factory() as db:
        assert db.get(User, 1).tenant_id is None
        assert list(db.scalars(select(Tenant))) == []
    assert notices == []
    assert service.provision_trial_for_user(user_id=1, username="same") is not None
