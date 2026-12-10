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


def test_large_discovery_batches_only_authorized_current_versions(tmp_path, monkeypatch):
    import pytest

    actor = Actor("e", "employee", "e", 11)
    store.reset_for_tests(str(tmp_path / "discovery.sqlite"))
    conn = store._connect()
    try:
        conn.execute("INSERT INTO principals VALUES (11, 'e', 'employee')")
        conn.execute("INSERT INTO principals VALUES (11, 'r', 'readonly')")
        with conn:
            conn.execute("BEGIN")
            for i in range(505):
                key = f"tool{i:04}"
                conn.execute(
                    "INSERT INTO tools VALUES (?,11,?,?,?,'published',?,?,?,1,'t','t')",
                    (
                        key,
                        key,
                        key,
                        key,
                        "employee" if i >= 503 else "tenant",
                        "e" if i == 503 else "other",
                        f"v{i}",
                    ),
                )
                # Inaccessible tools deliberately have no valid version.
                if i < 500 or i == 503:
                    conn.execute(
                        """INSERT INTO versions VALUES (?, ?, 11, 1, 'n', 'd', '{}',
                           'stable', 'a', 't', 't')""",
                        (f"v{i}", key),
                    )
                conn.execute(
                    """INSERT INTO permissions VALUES (?, ?, ?, ?, ?, 'grant',
                       'a', 't', 't', NULL, NULL)""",
                    (
                        key,
                        22 if i == 502 else 11,
                        key,
                        "employee" if i >= 503 else "role",
                        "e" if i >= 503 else "employee",
                    ),
                )
            conn.executemany(
                """INSERT INTO permissions VALUES (?,11,?,?,?,'deny','a','t','t',?,NULL)""",
                [
                    ("a", "tool0500", "employee", "e", None),
                    ("b", "tool0501", "role", "employee", None),
                    ("c", "tool0000", "employee", "e", "t"),
                ],
            )
        queries = []

        def traced():
            db = store._connect()
            db.set_trace_callback(queries.append)
            return db

        monkeypatch.setattr(service, "_connect", traced)
        expected = [f"tool{i:04}" for i in range(500)] + ["tool0503"]
        for _ in range(2):
            queries.clear()
            tools = service.discovery(actor)["tools"]
            assert [item["tool_id"] for item in tools] == expected
            assert all(item["kind"] == "definition" and not item["executable"] for item in tools)
            selects = [sql for sql in queries if sql.strip().upper().startswith("SELECT")]
            assert 1 < len(selects) <= 20
            versions = [sql for sql in selects if "versions" in sql]
            assert versions and all(
                "tool0500" not in sql and "tool0502" not in sql for sql in versions
            )
        assert service.discovery(Actor("r", "readonly", "r", 11)) == {"tools": []}
        with pytest.raises(service.ToolLifecycleError, match="员工不存在"):
            service.discovery(Actor("x", "employee", "x", 11))
        with pytest.raises(service.ToolLifecycleError) as missing:
            service.discovery(Actor("a", "admin", None, 11))
        assert missing.value.code == "unknown_version"
        conn.execute("UPDATE versions SET tenant_id=22 WHERE id='v0'")
        with pytest.raises(service.ToolLifecycleError) as foreign:
            service.discovery(actor)
        assert foreign.value.code == "unknown_version"
    finally:
        conn.close()
        store.reset_for_tests(None)


def test_discovery_snapshot_cannot_repopulate_cache_after_rollback_or_revocation(
    tmp_path, monkeypatch
):
    import pytest

    admin = Actor("a", "admin", None, 11)
    actor = Actor("e", "employee", "e", 11)
    store.reset_for_tests(str(tmp_path / "snapshot.sqlite"))
    try:
        service.register_principal(admin, {"principal_id": "e", "role": "employee"})
        first = service.create_tool(admin, _base_body("sample"))
        tool = first["id"]
        service.publish_tool(admin, tool, {"scope": "tenant"})
        latest = service.update_tool(admin, tool, {"expected_version": 1, "description": "v2"})
        with sqlite3.connect(store.db_path()) as db:
            grant = db.execute("SELECT id FROM permissions WHERE tool_id=?", (tool,)).fetchone()[0]
        db.close()

        def change_after_permissions(conn, viewer, rows):
            # Commit on independent connections while discovery holds its WAL snapshot.
            service.rollback_tool(admin, tool, {"version_id": first["current_version_id"]})
            service.revoke_permission(admin, grant)
            return store._discovery_specs(conn, viewer, rows)

        with monkeypatch.context() as patch:
            patch.setattr(service, "_discovery_specs", change_after_permissions)
            snapshot = service.discovery(actor)
        assert snapshot["tools"][0]["version_id"] == latest["current_version_id"]
        assert not store._CACHE
        assert service.discovery(actor) == {"tools": []}
        assert service.discovery(admin)["tools"][0]["version_id"] == first["current_version_id"]
        with pytest.raises(service.ToolLifecycleError) as denied:
            service.invoke_tool(actor, tool, {"arguments": {"name": "fresh"}})
        assert denied.value.code == "invoke_forbidden"
        service.register_principal(admin, {"principal_id": "e", "role": "readonly"})
        with pytest.raises(service.ToolLifecycleError) as changed:
            service.discovery(actor)
        assert changed.value.code == "forged_employee"
    finally:
        store.reset_for_tests(None)
