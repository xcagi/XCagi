"""Regression tests for indexed client_message_id lookup in TaskConversationStore (#2159)."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.application.task_conversation_store import TaskConversationStore
from app.db import Base
from app.db.models.ai import AIConversation, AIConversationSession
from app.db.models.user import User


def test_save_message_uses_client_message_id_index_and_supports_legacy_null_rows(
    tmp_path, monkeypatch
) -> None:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'conv_idx.sqlite3'}")
    Base.metadata.create_all(
        engine,
        tables=[User.__table__, AIConversationSession.__table__, AIConversation.__table__],
    )
    SessionLocal = sessionmaker(bind=engine)
    with SessionLocal() as db:
        db.add(User(id=41, username="u41", password="x"))
        db.commit()
    monkeypatch.setattr("app.application.task_conversation_store.get_db", lambda: SessionLocal())

    store = TaskConversationStore()
    first_id = store.save_message(
        session_id="sess-1",
        user_id=41,
        role="user",
        content="hello",
        client_message_id="client_001",
    )
    # Retry with same content returns same id via indexed column.
    assert (
        store.save_message(
            session_id="sess-1",
            user_id=41,
            role="user",
            content="hello",
            client_message_id="client_001",
        )
        == first_id
    )
    # Retry with mismatched content is rejected.
    with pytest.raises(ValueError, match="does not match"):
        store.save_message(
            session_id="sess-1",
            user_id=41,
            role="user",
            content="tampered",
            client_message_id="client_001",
        )

    # Verify SQLite query plan uses ix_ai_conversations_client_message_id.
    with engine.connect() as conn:
        plan = " ".join(
            str(row)
            for row in conn.execute(
                text(
                    "EXPLAIN QUERY PLAN SELECT id FROM ai_conversations "
                    "WHERE session_id='sess-1' AND user_id='41' AND client_message_id='client_001'"
                )
            ).fetchall()
        )
        assert "ix_ai_conversations_client_message_id" in plan

    # Legacy row with NULL client_message_id column still deduplicates via metadata fallback.
    with SessionLocal() as db:
        legacy = AIConversation(
            session_id="sess-1",
            user_id="41",
            role="user",
            content="legacy msg",
            conversation_metadata=json.dumps({"client_message_id": "legacy_001"}),
            client_message_id=None,
        )
        db.add(legacy)
        db.commit()
        legacy_id = int(legacy.id)

    assert (
        store.save_message(
            session_id="sess-1",
            user_id=41,
            role="user",
            content="legacy msg",
            client_message_id="legacy_001",
        )
        == legacy_id
    )
    engine.dispose()
