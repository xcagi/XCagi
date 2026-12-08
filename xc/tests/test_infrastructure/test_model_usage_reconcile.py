"""Reconcile derived counters against a real, isolated SQLite ledger."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from app.infrastructure.billing import model_usage as usage
from app.infrastructure.billing import tenant_budget
from app.infrastructure.billing.model_usage_reconcile import reconcile_summary
from tests.test_infrastructure.usage_summary_checks import sql_summary


def run_cli(path, *flags):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "app.infrastructure.billing.model_usage_reconcile",
            "--database",
            str(path),
            *flags,
        ],
        capture_output=True,
        text=True,
        timeout=45,
    )


def original_records(db):
    tables = [
        "entries",
        "wallets",
        "migration",
        "tenant_budget_revisions",
        "tenant_budget_admissions",
    ]
    return {
        table: db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables
    }


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "test.json"))
    monkeypatch.setenv("MODEL_USAGE_WALLET_BACKEND", "local")
    for tenant in ("tenant-a", "tenant-b"):
        tenant_budget.configure_budget(tenant, f"owner-{tenant}", 60, 0)
    usage.set_model_wallet_balance("user-a", 100)
    usage.set_model_wallet_balance("user-b", 50)
    usage.record_model_usage(
        usage_key="a-model",
        user_id="user-a",
        run_id="a-run",
        cost_units=7,
        total_tokens=41,
        metadata={"usage_scope": {"tenant_id": "tenant-a", "task_id": "a-task"}},
        source="xiaox.model_gateway",
    )
    usage.record_tool_usage(
        usage_key="b-tool",
        user_id="user-b",
        run_id="b-run",
        cost_units=4,
        status="pre_execution",
        metadata={"usage_scope": {"tenant_id": "tenant-b", "task_id": "b-task"}},
        source="agent_orchestrator.tool_call",
    )
    assert (
        usage.refund_tool_usage(usage_key="b-tool", refund_key="b-refund")["refund_status"]
        == "refunded"
    )
    return usage.model_usage_database_path()


def test_preview_repair_repeat_export_and_tenant_ownership(ledger, tmp_path):
    tenant_views = [usage.tenant_usage_summary(t) for t in ("tenant-a", "tenant-b")]
    assert [v["settled_usage_units"] for v in tenant_views] == [7, 4]
    assert [v["refunded_units"] for v in tenant_views] == [0, 4]
    with closing(sqlite3.connect(ledger)) as db, db:
        expected = sql_summary(db)
        assert expected == dict(db.execute("SELECT * FROM summary"))
        original = original_records(db)
        db.execute("UPDATE summary SET value=value+10")
        db.execute("DELETE FROM summary WHERE name='token_total'")
        drifted = dict(db.execute("SELECT * FROM summary"))
    preview = run_cli(ledger)
    assert preview.returncode == 1, preview.stderr
    report = json.loads(preview.stdout)
    assert report["status"] == "drift" and report["expected"] == expected
    assert report["differences"] == {
        k: {"stored": drifted.get(k), "expected": v} for k, v in expected.items()
    }
    with closing(sqlite3.connect(ledger)) as db:
        assert dict(db.execute("SELECT * FROM summary")) == drifted
    applied = run_cli(ledger, "--apply")
    assert applied.returncode == 0, applied.stderr
    assert json.loads(applied.stdout) == {**report, "status": "repaired"}
    with closing(sqlite3.connect(ledger)) as db, db:
        assert dict(db.execute("SELECT * FROM summary")) == sql_summary(db)
        assert original_records(db) == original
        db.execute(
            "CREATE TRIGGER forbid_rewrite BEFORE INSERT ON summary "
            "BEGIN SELECT RAISE(ABORT,'unexpected rewrite'); END"
        )
    assert [usage.tenant_usage_summary(t) for t in ("tenant-a", "tenant-b")] == tenant_views
    for flags in ((), ("--apply",)):
        rerun = run_cli(ledger, *flags)
        assert rerun.returncode == 0, rerun.stderr
        assert json.loads(rerun.stdout) == {
            "status": "clean",
            "expected": expected,
            "differences": {},
        }
    exported = tmp_path / "snapshot.json"
    usage.export_model_usage_ledger(exported)
    snapshot = json.loads(exported.read_text())
    assert snapshot["summary"] == expected and len(snapshot["entries"]) == 2
    assert snapshot["wallets"]["user-a"]["balance_units"] == 93
    assert snapshot["wallets"]["user-b"]["balance_units"] == 50


def test_apply_rolls_back_partial_writes_and_blocks_side_effects(ledger):
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("UPDATE summary SET value=value+1")
        before = dict(db.execute("SELECT * FROM summary"))
        original = original_records(db)
        db.execute(
            "CREATE TRIGGER stop_second BEFORE UPDATE ON summary "
            "WHEN NEW.name='cost_units_total' BEGIN SELECT RAISE(ABORT,'stop'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="stop"):
        reconcile_summary(ledger, apply=True)
    with closing(sqlite3.connect(ledger)) as db, db:
        assert dict(db.execute("SELECT * FROM summary")) == before
        db.execute("DROP TRIGGER stop_second")
        db.execute(
            "CREATE TRIGGER wallet_side_effect AFTER UPDATE ON summary "
            "BEGIN DELETE FROM wallets; END"
        )
    with pytest.raises(sqlite3.DatabaseError, match="authorized"):
        reconcile_summary(ledger, apply=True)
    with closing(sqlite3.connect(ledger)) as db:
        assert dict(db.execute("SELECT * FROM summary")) == before
        assert original_records(db) == original


def test_pending_and_empty_v1_ledger_and_reject_invalid_input(tmp_path, monkeypatch):
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(tmp_path / "old.json"))
    database = usage.model_usage_database_path()
    assert run_cli(database, "--apply").returncode == 2
    assert not database.exists()
    with usage._usage_db(write=True) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        usage._save_entry(db, {"usage_key": "pending", "cost_units": 700}, state="pending")
        db.execute("UPDATE summary SET value=100 WHERE name='cost_units_total'")
    assert reconcile_summary(database, apply=True)["status"] == "repaired"
    with closing(sqlite3.connect(database)) as db, db:
        assert dict(db.execute("SELECT * FROM summary")) == sql_summary(db)
        assert db.execute("SELECT state FROM entries").fetchall() == [("pending",)]
        db.execute("UPDATE entries SET state='complete',payload='[]'")
        db.execute("UPDATE summary SET value=200 WHERE name='cost_units_total'")
    with pytest.raises(ValueError, match="completed usage entry"):
        reconcile_summary(database, apply=True)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT value FROM summary WHERE name='cost_units_total'").fetchone() == (
            200,
        )


def test_repair_waits_for_writer_then_uses_committed_receipts(ledger):
    script = """
import sqlite3, sys
from pathlib import Path
from app.infrastructure.billing.model_usage_reconcile import reconcile_summary
from tests.test_infrastructure.usage_summary_checks import sql_summary
connect = sqlite3.connect
def traced(*args, **kwargs):
    db = connect(*args, **kwargs)
    db.set_trace_callback(lambda sql: print(sql, flush=True) if sql == 'BEGIN IMMEDIATE' else None)
    return db
sqlite3.connect = traced
assert reconcile_summary(Path(sys.argv[1]), apply=True)['status'] == 'repaired'
"""
    with closing(sqlite3.connect(ledger)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        usage._save_entry(writer, {"usage_key": "concurrent", "cost_units": 9})
        writer.execute("UPDATE summary SET value=value+13 WHERE name='cost_units_total'")
        with subprocess.Popen(
            [sys.executable, "-c", script, str(ledger)], stdout=subprocess.PIPE, text=True
        ) as child:
            try:
                assert child.stdout.readline().strip() == "BEGIN IMMEDIATE"
                writer.commit()
                assert child.wait(timeout=40) == 0
            finally:
                child.kill()
    with closing(sqlite3.connect(ledger)) as db:
        expected = sql_summary(db)
        assert expected["entry_count"] == 3 and expected["cost_units_total"] == 20
        assert dict(db.execute("SELECT * FROM summary")) == expected
