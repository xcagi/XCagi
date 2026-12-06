"""Scoped host display preferences, including independent connections and processes."""

from __future__ import annotations

import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app import db as host
from app.application.conversation_state_service import ConversationStateService
from app.db.models import UserPreference
from app.domain.shared_services.user_preference_service import UserPreferenceService
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def _service(tenant_id="7", mod_id=""):
    return ConversationStateService(tenant_id=tenant_id, mod_id=mod_id)


@pytest.fixture
def display_engine(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'host.sqlite'}")
    UserPreference.__table__.create(engine)
    monkeypatch.setattr(host, "HostSessionLocal", sessionmaker(bind=engine))
    try:
        yield engine
    finally:
        engine.dispose()


def test_missing_reads_do_not_create_rows_and_legacy_bytes_are_preserved(
    display_engine, monkeypatch, tmp_path
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    legacy = tmp_path / "conversation_state.jsonl"
    original = b'{"user_id":1,"conversation_id":"new","unread_count":94}\nunknown-line\n'
    legacy.write_bytes(original)
    scope = {"user_id": 1, "conversation_id": "new"}
    assert _service().get_state(**scope)["unread_count"] == 0
    assert _service().get_all_states(user_id=1) == []
    changed = _service().mark_unread(**scope)
    assert changed["unread_count"] == 1
    assert _service().get_state(**scope) == changed
    assert _service().get_all_states(user_id=1) == [changed]
    assert legacy.read_bytes() == original


@pytest.mark.parametrize("identifier", ["assistant", "cs", "codex", "cursor", "trae", "claude"])
def test_first_mutation_respects_builtin_pin(display_engine, identifier):
    scope = {"user_id": 1, "conversation_id": f"pinned:{identifier}"}
    assert _service().mark_unread(**scope)["is_pinned"]
    assert not _service().toggle_pinned(**scope)["is_pinned"]
    assert _service().toggle_pinned(**scope)["is_pinned"]


def test_scope_delete_special_characters_and_flags(display_engine):
    scope = {"user_id": 1, "conversation_id": "个人/%_\n员工"}
    service = _service("17", "mod-a")
    assert service.mark_unread(**scope)["unread_count"] == 1
    assert service.mark_unread(**scope)["unread_count"] == 2
    assert service.mark_read(**scope)["unread_count"] == 0
    assert service.toggle_hidden(**scope)["is_hidden"]
    assert not service.toggle_followed(**scope)["is_followed"]
    assert service.toggle_pinned(**scope)["is_pinned"]
    for other in [_service("17", ""), _service("18", "mod-a"), _service("17", "mod-b")]:
        assert other.get_all_states(user_id=1) == []
        assert not other.delete(**scope)["deleted"]
    assert service.get_all_states(user_id=2) == []
    assert service.delete(**scope) == {"conversation_id": scope["conversation_id"], "deleted": True}
    assert not service.delete(**scope)["deleted"]
    assert service.get_all_states(user_id=1) == []


def test_parallel_instances_preserve_both_changes(display_engine):
    barrier = Barrier(2)
    scope = {"user_id": 5, "conversation_id": "same"}

    def update(action):
        service = _service()
        barrier.wait(timeout=15)
        return getattr(service, action)(**scope)

    with ThreadPoolExecutor(max_workers=2) as executor:
        pin, unread = executor.map(update, ["toggle_pinned", "mark_unread"])
    assert pin["is_pinned"]
    assert unread["unread_count"] == 1
    stored = _service().get_state(**scope)
    assert stored["unread_count"] == 1 and stored["is_pinned"]


def _increment_in_process(db_url, barrier, count):
    engine = create_engine(db_url)
    host.HostSessionLocal = sessionmaker(bind=engine)
    try:
        barrier.wait(timeout=30)
        for _ in range(count):
            _service().mark_unread(user_id=1, conversation_id="same")
    finally:
        engine.dispose()


@pytest.fixture(params=["sqlite", "postgres"])
def concurrent_engine(request, display_engine, monkeypatch):
    if request.param == "sqlite":
        yield display_engine
        return
    import os
    from uuid import uuid4

    from sqlalchemy.engine import make_url
    from sqlalchemy.schema import CreateSchema, DropSchema

    url = os.environ.get("XCAGI_TEST_AGENT_POSTGRES_URL")
    if not url:
        pytest.skip("requires CI PostgreSQL service")
    admin = create_engine(url)
    schema = "display_" + uuid4().hex
    engine = create_engine(make_url(url).update_query_dict({"options": f"-csearch_path={schema}"}))
    with admin.begin() as db:
        db.execute(CreateSchema(schema))
    try:
        UserPreference.__table__.create(engine)
        monkeypatch.setattr(host, "HostSessionLocal", sessionmaker(bind=engine))
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(DropSchema(schema, cascade=True))
        admin.dispose()


def test_parallel_spawned_processes_share_host_lock(concurrent_engine):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    peers = [
        ctx.Process(
            target=_increment_in_process,
            args=(concurrent_engine.url.render_as_string(hide_password=False), barrier, 7),
        )
        for _ in range(2)
    ]
    try:
        for peer in peers:
            peer.start()
        for peer in peers:
            peer.join(60)
            assert peer.exitcode == 0
        assert _service().get_state(user_id=1, conversation_id="same")["unread_count"] == 14
    finally:
        for peer in peers:
            if peer.is_alive():
                peer.terminate()
                peer.join()


def test_corrupt_or_failed_write_does_not_reset_previous_state(display_engine):
    scope = {"user_id": 3, "conversation_id": "preserve"}
    first = _service().mark_unread(**scope)
    with display_engine.begin() as db:
        db.exec_driver_sql(
            "CREATE TRIGGER reject_display BEFORE UPDATE ON user_preferences BEGIN SELECT RAISE(FAIL,'unavailable'); END"
        )
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        _service().toggle_followed(**scope)
    assert _service().get_state(**scope) == first
    with display_engine.begin() as db:
        db.exec_driver_sql("DROP TRIGGER reject_display")
        db.exec_driver_sql("UPDATE user_preferences SET preference_value='broken'")
    with pytest.raises(ValueError):
        _service().mark_unread(**scope)
    with display_engine.connect() as db:
        assert db.scalar(select(UserPreference.preference_value)) == "broken"


def test_generic_preference_commands_cannot_modify_scoped_display_rows(display_engine):
    scope = {"user_id": 3, "conversation_id": "private"}
    result = _service().toggle_hidden(**scope)
    with display_engine.connect() as db:
        owner, key = db.execute(select(UserPreference.user_id, UserPreference.preference_key)).one()
    generic = UserPreferenceService()
    with pytest.raises(ValueError, match="scoped_service"):
        generic.get_all_preferences(owner)
    with pytest.raises(ValueError, match="scoped_service"):
        generic.get_preference(owner, key)
    with pytest.raises(ValueError, match="scoped_service"):
        generic.set_preference(owner, key, "{}")
    with pytest.raises(ValueError, match="scoped_service"):
        generic.delete_preference(owner, key)
    assert _service().get_state(**scope) == result


def test_http_list_and_mutations_share_one_authorized_scope(trusted_actor):
    from app.db.models import AIConversation, AIConversationSession
    from app.fastapi_routes.mobile_extensions.routes_conversations import router
    from app.request_active_mod_ctx import (
        parse_active_mod_header,
        reset_request_active_mod_id,
        set_request_active_mod_id,
    )

    alice = trusted_actor(user_id=7, mod_id="work")
    bob = trusted_actor(user_id=8, tenant_id=8)
    with alice.factory.begin() as db:
        db.add(AIConversationSession(session_id="shared", user_id=7))
        db.flush()
        db.add(AIConversation(session_id="shared", user_id="7", role="user", content="fixture"))

    app = FastAPI()
    app.include_router(router, prefix="/api/mobile/v1")

    @app.middleware("http")
    async def bind_selected_mod(request, call_next):
        token = set_request_active_mod_id(parse_active_mod_header(request.headers))
        try:
            return await call_next(request)
        finally:
            reset_request_active_mod_id(token)

    prefix = "/api/mobile/v1/conversations"
    host_headers = {"X-Session-ID": alice.session_id}
    with TestClient(app) as client:
        assert client.get(prefix + "/states").status_code == 401
        unread = client.post(prefix + "/shared/mark-unread", headers=alice.headers)
        assert unread.status_code == 200, unread.text
        assert unread.json()["data"]["unread_count"] == 1
        assert client.get(prefix + "/states", headers=alice.headers).json()["data"] == [
            unread.json()["data"]
        ]
        assert client.get(prefix + "/states", headers=host_headers).json()["data"] == []
        assert client.get(prefix + "/states", headers=bob.headers).json()["data"] == []
        unauthorized = {**host_headers, "X-XCAGI-Active-Mod-Id": "other"}
        assert client.get(prefix + "/states", headers=unauthorized).status_code == 403
        assert client.put(prefix + "/shared/pin", headers=unauthorized).status_code == 403
        assert (
            client.delete(prefix + "/shared", headers=host_headers).json()["data"]["deleted"]
            is False
        )
        assert (
            client.delete(prefix + "/shared", headers=alice.headers).json()["data"]["deleted"]
            is True
        )
        assert client.get(prefix + "/states", headers=alice.headers).json()["data"] == []
    with alice.factory() as db:
        assert (
            db.scalar(select(AIConversation.content).where(AIConversation.session_id == "shared"))
            == "fixture"
        )


def test_reviewed_migration_and_replay_preserve_sources_live_changes_and_deletes(
    display_engine, tmp_path
):
    import hashlib
    import json

    from scripts.ops.import_conversation_display import import_reviewed

    source = tmp_path / "conversation_state.jsonl"
    review = tmp_path / "review.json"
    ids = ["imported", "newer", "deleted"]
    rows, entries = [], []
    for num, cid in enumerate(ids, start=1):
        raw = (
            json.dumps(
                {
                    "user_id": 7,
                    "conversation_id": cid,
                    "is_pinned": True,
                    "is_hidden": False,
                    "is_followed": True,
                    "unread_count": 13,
                }
            )
            + "\r\n"
        ).encode()
        rows.append(raw)
        entries.append(
            {
                "line": num,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "user_id": 7,
                "tenant_id": 7,
                "mod_id": "mod-a",
                "conversation_id": cid,
                "evidence": f"review:{num}",
            }
        )
    original = b"".join(rows) + b"unattributed\xff\n"
    source.write_bytes(original)
    manifest = {"source_sha256": hashlib.sha256(original).hexdigest(), "rows": entries}
    review.write_text(json.dumps(manifest))

    def apply():
        return import_reviewed(source, review, apply=True)

    service = _service("7", "mod-a")
    newer = service.toggle_hidden(user_id=7, conversation_id="newer")
    service.delete(user_id=7, conversation_id="deleted")
    assert import_reviewed(source, review) == {
        "unreviewed": 1,
        "eligible": 1,
        "preserved_current": 2,
    }
    assert service.get_all_states(user_id=7) == [newer]
    assert apply() == {"unreviewed": 1, "imported": 1, "preserved_current": 2}
    assert service.get_state(user_id=7, conversation_id="imported")["unread_count"] == 13
    service.delete(user_id=7, conversation_id="imported")
    assert apply() == {"unreviewed": 1, "already_reviewed": 3}
    assert service.get_all_states(user_id=7) == [newer]
    assert _service("7", "").get_all_states(user_id=7) == []
    entries[0]["mod_id"] = "different"
    review.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="different mapping"):
        apply()
    assert _service("7", "different").get_all_states(user_id=7) == []
    entries[0]["mod_id"] = "mod-a"
    entries[1]["sha256"] = "0" * 64
    review.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="approved bytes"):
        apply()
    assert source.read_bytes() == original


def test_legacy_identity_cannot_move_with_file_bytes_or_position(concurrent_engine, tmp_path):
    import hashlib
    import json

    from scripts.ops.import_conversation_display import import_reviewed

    user_id = 27
    cid = "original/员工"
    state = {
        "user_id": user_id,
        "conversation_id": cid,
        "is_pinned": True,
        "is_followed": True,
        "is_hidden": False,
        "unread_count": 4,
    }
    compact = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    different_bytes = json.dumps(state, ensure_ascii=True, sort_keys=True).encode() + b"\r\n"
    unreviewed = b"old unreviewed row\n"

    def prepare(name, lines, selected, mod_id):
        source = tmp_path / f"{name}.jsonl"
        evidence = tmp_path / f"{name}.json"
        data = b"".join(lines)
        source.write_bytes(data)
        row = {
            "user_id": user_id,
            "conversation_id": cid,
            "tenant_id": 7,
            "mod_id": mod_id,
            "line": selected,
            "sha256": hashlib.sha256(lines[selected - 1]).hexdigest(),
            "evidence": f"independent-review/{name}",
        }
        evidence.write_text(
            json.dumps({"source_sha256": hashlib.sha256(data).hexdigest(), "rows": [row]})
        )
        return source, evidence, data

    first = prepare("original", [compact], 1, "mod-a")
    appended = prepare("appended", [compact, unreviewed], 1, "mod-b")
    barrier = Barrier(2)

    def claim(files):
        barrier.wait(timeout=15)
        try:
            return import_reviewed(*files[:2], apply=True).get("imported")
        except ValueError as error:
            assert "different mapping" in str(error)
            return 0

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, [first, appended]))
    assert sorted(results) == [0, 1]
    winner, loser = ("mod-a", "mod-b") if results[0] else ("mod-b", "mod-a")
    assert _service("7", loser).get_all_states(user_id=user_id) == []
    winning_service = _service("7", winner)
    assert winning_service.get_state(user_id=user_id, conversation_id=cid) == state
    winning_service.delete(user_id=user_id, conversation_id=cid)
    reordered_same = prepare("reordered-same", [unreviewed, different_bytes], 2, winner)
    reordered_other = prepare("reordered-other", [unreviewed, different_bytes], 2, loser)
    assert import_reviewed(*reordered_same[:2], apply=True) == {
        "unreviewed": 1,
        "already_reviewed": 1,
    }
    for apply in (False, True):
        with pytest.raises(ValueError, match="different mapping"):
            import_reviewed(*reordered_other[:2], apply=apply)
    assert winning_service.get_all_states(user_id=user_id) == []
    assert _service("7", loser).get_all_states(user_id=user_id) == []
    for source, _review, original in (first, appended, reordered_same, reordered_other):
        assert source.read_bytes() == original
