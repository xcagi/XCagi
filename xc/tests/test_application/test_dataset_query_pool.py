from concurrent.futures import ThreadPoolExecutor, wait
from threading import Barrier, BoundedSemaphore, Event

import pytest

from app.application.dataset_rag import automatic_recall as recall


@pytest.fixture
def query_pool(monkeypatch):
    with ThreadPoolExecutor(max_workers=4) as executor:
        monkeypatch.setattr(recall, "DATASET_QUERY_POOL", executor)
        monkeypatch.setattr(recall, "_DATASET_QUERY_SLOTS", BoundedSemaphore(20))
        yield executor


def test_cancelled_work_stays_charged_until_dequeued(query_pool):
    ready, gate = Barrier(5), Event()

    def hold():
        ready.wait(timeout=5)
        gate.wait(timeout=10)

    running = [recall.submit_dataset_query(hold) for _ in range(4)]
    ready.wait(timeout=5)
    invoked = []
    try:

        def wave(_):
            futures = [recall.submit_dataset_query(invoked.append, 1) for _ in range(16)]
            done, pending = wait(futures, timeout=0.01)
            for f in done:
                with pytest.raises(TimeoutError):
                    f.result()
            for f in pending:
                assert f.cancel()

        for count in (1, 8, 16, 100):
            with ThreadPoolExecutor(max_workers=min(count, 16)) as callers:
                list(callers.map(wave, range(count)))
            assert query_pool._work_queue.qsize() == 16
    finally:
        gate.set()
    wait(running, timeout=5)
    query_pool.shutdown(wait=True)
    assert invoked == []
    assert all(recall._DATASET_QUERY_SLOTS.acquire(blocking=False) for _ in range(20))
    assert not recall._DATASET_QUERY_SLOTS.acquire(blocking=False)


def test_expired_work_never_runs_and_pool_recovers(query_pool, monkeypatch):
    monkeypatch.setattr(recall, "_QUERY_TIMEOUT_SECONDS", 0.1)
    ready, gate = Barrier(5), Event()

    def hold():
        ready.wait(timeout=5)
        gate.wait(timeout=10)

    running = [recall.submit_dataset_query(hold) for _ in range(4)]
    ready.wait(timeout=5)
    invoked = []
    try:
        late = recall.submit_dataset_query(invoked.append, 1)
        assert not wait([late], timeout=0.2).done
    finally:
        gate.set()
    with pytest.raises(TimeoutError):
        late.result(timeout=5)
    wait(running, timeout=5)
    assert invoked == []
    assert recall.submit_dataset_query(lambda: 42).result(timeout=5) == 42


def test_failed_query_releases_slot_and_preserves_exception(query_pool):
    def fail():
        raise ValueError("query failed")

    with pytest.raises(ValueError, match="query failed"):
        recall.submit_dataset_query(fail).result(timeout=5)
    assert recall.submit_dataset_query(lambda: 42).result(timeout=5) == 42


def test_executor_submission_failure_releases_slot(query_pool):
    query_pool.shutdown()
    for _ in range(25):
        with pytest.raises(RuntimeError):
            recall.submit_dataset_query(lambda: None)
    assert all(recall._DATASET_QUERY_SLOTS.acquire(blocking=False) for _ in range(20))
