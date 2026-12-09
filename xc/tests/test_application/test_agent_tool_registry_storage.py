"""A workspace switch reads its own initialized registry, including cached lists."""

import sqlite3

from app.application import agent_tool_lifecycle as service
from app.application import agent_tool_registry_store as store
from app.application.agent_tool_lifecycle import Actor
from tests.fixtures.agent_tool_lifecycle_support import _base_body


def test_registry_switch_and_replaced_database_do_not_reuse_schema_or_tool_cache(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(store, "_DB_OVERRIDE", None)
    monkeypatch.setattr(store, "_SCHEMA_READY", None)
    monkeypatch.setattr(store, "_CACHE", type(store._CACHE)())
    first, second = tmp_path / "first.sqlite", tmp_path / "second.sqlite"
    actor = Actor(actor_id="admin", role="admin", employee_id=None, tenant_id=11)
    monkeypatch.setenv("XCAGI_AGENT_TOOL_DB", str(first))
    service.create_tool(actor, _base_body("original_only"))
    assert len(service.list_tools(actor, {})["items"]) == 1
    monkeypatch.setenv("XCAGI_AGENT_TOOL_DB", str(second))
    assert service.list_tools(actor, {})["items"] == []
    assert service.list_tools(actor, {})["items"] == []
    monkeypatch.setenv("XCAGI_AGENT_TOOL_DB", str(first))
    assert len(service.list_tools(actor, {})["items"]) == 1
    # Replace only this test's closed database; the empty replacement cannot
    # inherit either the first database's ready flag or its cached tool list.
    replacement = tmp_path / "empty.sqlite"
    replacement.touch()
    replacement.replace(first)
    assert service.list_tools(actor, {})["items"] == []


def test_listing_cache_evicts_cold_queries_and_preserves_hot_results(tmp_path, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(store, "_CACHE_MAX_ENTRIES", 3)
    store.reset_for_tests(str(tmp_path / "accepted-catalog.sqlite"))
    actor = Actor("admin", "admin", None, 11)
    try:
        service.create_tool(actor, _base_body("needle"))
        with patch.object(service, "_list_uncached", wraps=service._list_uncached) as reads:
            for query in ("needle", "cold", "new", "needle", "newer", "needle"):
                result = service.list_tools(actor, {"q": query})
                assert bool(result["items"]) == (query == "needle")
            assert reads.call_count == 4
            assert len(store._CACHE) == 3
            assert not service.list_tools(actor, {"q": "cold"})["items"]
            assert reads.call_count == 5
            assert len(store._CACHE) == 3
    finally:
        store.reset_for_tests(None)


def test_large_queries_and_results_do_not_displace_small_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_CACHE_MAX_KEY_PART_CHARS", 5)
    monkeypatch.setattr(store, "_CACHE_MAX_RESULT_CHARS", 16)
    store.reset_for_tests(str(tmp_path / "bounds.sqlite"))
    try:
        assert store._cached(("small",), lambda: [1]) == [1]
        assert store._cached(("too-long",), lambda: [2]) == [2]
        assert store._cached(("large",), lambda: ["X" * 50]) == ["X" * 50]
        assert len(store._CACHE) == 1

        def invalidated_during_build():
            store._bump()
            return [3]

        assert store._cached(("stale",), invalidated_during_build) == [3]
        assert len(store._CACHE) == 0
    finally:
        store.reset_for_tests(None)


def test_active_permission_index_upgrades_existing_registry_and_tracks_revocation(tmp_path):
    path = tmp_path / "permissions.sqlite"
    # Recreate the preceding schema, including its existing historical records.
    old_ddl = store._DDL.replace(
        "CREATE INDEX IF NOT EXISTS idx_permissions_active\n"
        "  ON permissions(tool_id, subject_type, subject_id, effect) WHERE revoked_at IS NULL;\n",
        "",
    )
    with sqlite3.connect(path) as old:
        old.executescript(old_ddl)
        old.executemany(
            "INSERT INTO permissions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ("history", 22, "other", "role", "employee", "grant", "a", "t", "t", "t", "t"),
                ("grant", 11, "target", "role", "employee", "grant", "a", "t", "t", None, None),
                ("deny", 11, "target", "employee", "e", "deny", "a", "t", "t", "t", "t"),
            ),
        )
    old.close()
    store.reset_for_tests(str(path))
    try:
        conn = store._connect()
        try:
            plan = conn.execute(
                "EXPLAIN QUERY PLAN SELECT 1 FROM permissions "
                "WHERE tool_id = ? AND subject_type = ? AND subject_id = ? "
                "AND effect = ? AND revoked_at IS NULL LIMIT 1",
                ("target", "employee", "e", "deny"),
            ).fetchall()
            assert any("SEARCH" in row[3] and "idx_permissions_active" in row[3] for row in plan)
            assert store._active_effect(conn, "target", "role", "employee", "grant")
            assert not store._active_effect(conn, "target", "employee", "e", "deny")
            assert not store._active_effect(conn, "other", "role", "employee", "grant")
            conn.execute("UPDATE permissions SET revoked_at = NULL WHERE id = 'deny'")
            assert store._active_effect(conn, "target", "employee", "e", "deny")
            conn.execute("UPDATE permissions SET revoked_at = 't' WHERE id = 'grant'")
            assert not store._active_effect(conn, "target", "role", "employee", "grant")
            assert conn.execute("SELECT COUNT(*) FROM permissions").fetchone()[0] == 3
        finally:
            conn.close()
        store.reset_for_tests(str(path))
        conn = store._connect()
        try:
            assert not store._active_effect(conn, "target", "role", "employee", "grant")
            assert store._active_effect(conn, "target", "employee", "e", "deny")
            assert conn.execute("SELECT COUNT(*) FROM permissions").fetchone()[0] == 3
        finally:
            conn.close()
    finally:
        store.reset_for_tests(None)
