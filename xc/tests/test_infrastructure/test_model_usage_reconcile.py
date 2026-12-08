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
            *(["--database", str(path)] if path is not None else []),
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


def test_preview_repair_repeat_export_and_tenant_ownership(ledger, tmp_path, monkeypatch):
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
    workspace = tmp_path / "repair-output"
    apply_flags = ["--workspace", str(workspace), "--apply", "--expect", report["plan_sha256"]]
    assert run_cli(ledger, "--apply").returncode == 2
    source_bytes = ledger.read_bytes()
    applied = run_cli(ledger, *apply_flags)
    assert applied.returncode == 0, applied.stderr
    applied_report = json.loads(applied.stdout)
    assert applied_report["status"] == "repaired_copy"
    assert applied_report["snapshot_sha256"] == report["source_sha256"]
    assert (workspace / "snapshot.sqlite3").read_bytes() == source_bytes
    repaired = workspace / "repaired.sqlite3"
    with closing(sqlite3.connect(repaired)) as db:
        assert dict(db.execute("SELECT * FROM summary")) == sql_summary(db)
        assert original_records(db) == original
    repeated = run_cli(ledger, *apply_flags)
    assert repeated.returncode == 0, repeated.stderr
    assert json.loads(repeated.stdout)["status"] == "already_published"
    assert ledger.read_bytes() == source_bytes
    with closing(sqlite3.connect(ledger)) as db:
        assert dict(db.execute("SELECT * FROM summary")) == drifted
        assert original_records(db) == original
    assert run_cli(repaired).returncode == 0
    restore_flags = [
        "--workspace",
        str(workspace),
        "--restore",
        "--expect",
        report["source_sha256"],
    ]
    for status in ("restored_copy", "already_restored"):
        restored = run_cli(None, *restore_flags)
        assert restored.returncode == 0, restored.stderr
        assert json.loads(restored.stdout)["status"] == status
        assert (workspace / "restored.sqlite3").read_bytes() == source_bytes
    monkeypatch.setenv("MODEL_USAGE_LEDGER_PATH", str(repaired.with_suffix("")))
    assert [usage.tenant_usage_summary(t) for t in ("tenant-a", "tenant-b")] == tenant_views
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


def test_interrupted_publication_resumes_one_verified_plan(ledger, tmp_path):
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("UPDATE summary SET value=value+1")
    workspace = tmp_path / "recovery"
    report = json.loads(run_cli(ledger).stdout)
    expect = report["plan_sha256"]
    source = ledger.read_bytes()
    child = """
import os, sys
from pathlib import Path
from app.infrastructure.billing import model_usage_reconcile as cli
original = cli.reconcile_summary
def crash_after_private_commit(*args, **kwargs):
    result = original(*args, **kwargs)
    if kwargs.get('apply'):
        os._exit(41)
    return result
cli.reconcile_summary = crash_after_private_commit
cli.offline_summary(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
"""
    crash = subprocess.run(
        [sys.executable, "-c", child, str(ledger), str(workspace), expect], timeout=45
    )
    assert crash.returncode == 41
    assert (workspace / "snapshot.sqlite3").read_bytes() == source
    assert not (workspace / "repaired.sqlite3").exists() and ledger.read_bytes() == source
    args = [
        sys.executable,
        "-m",
        "app.infrastructure.billing.model_usage_reconcile",
        "--database",
        str(ledger),
        "--workspace",
        str(workspace),
        "--apply",
        "--expect",
        expect,
    ]
    with (
        subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as a,
        subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as b,
    ):
        statuses = [json.loads(p.communicate(timeout=45)[0])["status"] for p in (a, b)]
        assert a.returncode == b.returncode == 0
    assert sorted(statuses) == ["already_published", "repaired_copy"]
    snapshot = workspace / "snapshot.sqlite3"
    snapshot.write_bytes(source + b"changed")
    rejected = run_cli(
        None, "--workspace", str(workspace), "--restore", "--expect", report["source_sha256"]
    )
    assert rejected.returncode == 2 and not (workspace / "restored.sqlite3").exists()
    assert ledger.read_bytes() == source


def test_stale_or_live_source_never_publishes(ledger, tmp_path):
    workspace = tmp_path / "out"
    report = json.loads(run_cli(ledger).stdout)
    with closing(sqlite3.connect(ledger)) as db, db:
        db.execute("UPDATE summary SET value=value+1")
    flags = ["--workspace", str(workspace), "--apply", "--expect", report["plan_sha256"]]
    assert run_cli(ledger, *flags).returncode == 2 and not workspace.exists()
    with closing(sqlite3.connect(ledger)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE summary SET value=value+1")
        assert run_cli(ledger).returncode == 2
        assert run_cli(ledger, *flags).returncode == 2
        db.rollback()
    assert not workspace.exists()
