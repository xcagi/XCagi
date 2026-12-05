"""Assemble the default snapshot adapter behind the memory service's store port."""

import os
from collections.abc import Callable
from logging import Logger
from pathlib import Path

from app.application.user_memory.protocols import JsonObject
from app.domain.user_memory.records import UserMemory
from app.infrastructure.user_memory.persistence import MemoryRepository


def resolve_memory_path(default_dir: str, default_path: str) -> Path:
    """Use the same explicit path and directory precedence for both memory APIs."""
    configured_dir = os.environ.get("XCAGI_USER_MEMORY_DIR")
    memory_dir = Path(configured_dir or default_dir)
    return Path(
        os.environ.get("XCAGI_USER_MEMORY_JSON_PATH")
        or (memory_dir / "memory_store.json" if configured_dir else default_path)
    )


def create_memory_repository(
    *,
    storage_type: str,
    memory_path: Path,
    new_memory: Callable[[str], UserMemory],
    now: Callable[[], str],
    logger: Logger,
    deserialize: Callable[[JsonObject], UserMemory] = UserMemory.from_dict,
) -> MemoryRepository:
    return MemoryRepository(
        storage_type=storage_type,
        memory_path=memory_path,
        backend=None,
        new_memory=new_memory,
        now=now,
        logger=logger,
        deserialize=deserialize,
    )
