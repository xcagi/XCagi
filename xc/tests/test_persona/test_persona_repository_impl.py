# xc/tests/test_persona/test_persona_repository_impl.py
"""PersonaRepositoryImpl 真实持久化测试（sqlite :memory: roundtrip）。

替代原先的 mock 断言：现在直接对真实 ORM + sqlite 内存库做 save→find→update→delete
往返，证明画像确实落盘并能读回（cross-restart 持久化的核心保证）。
redis=None 时仅走 DB，结果确定性。
"""

from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.db_base import Base
from app.domain.persona.entities import PersonaProfile
from app.domain.persona.value_objects import PersonaAxes, RapportScore
from app.domain.shared_services.persona.persona_service import PersonaService
from app.infrastructure.persona.models import PersonaEventLogModel, PersonaProfileModel
from app.infrastructure.persona.persona_repository_impl import PersonaRepositoryImpl


@pytest.fixture
def session_factory():
    # StaticPool + 单连接：让所有 session 共享同一块内存库
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        engine,
        tables=[PersonaProfileModel.__table__, PersonaEventLogModel.__table__],
    )
    return sessionmaker(bind=engine)


@pytest.fixture
def repo(session_factory):
    return PersonaRepositoryImpl(redis=None, session_factory=session_factory)


class TestPersonaRepositoryRoundtrip:
    @pytest.mark.asyncio
    async def test_save_then_find_roundtrip(self, repo):
        profile = PersonaProfile.create("user-1", "零售业")
        await repo.save(profile)

        loaded = await repo.find_by_user_id("user-1")
        assert loaded is not None
        assert loaded.user_id == "user-1"
        assert loaded.identity.name == "门店管家"
        assert loaded.identity.business_domain == "retail"
        assert abs(loaded.axes.warmth - profile.axes.warmth) < 1e-6
        assert loaded.rapport.score == profile.rapport.score

    @pytest.mark.asyncio
    async def test_find_missing_returns_none(self, repo):
        assert await repo.find_by_user_id("nope") is None

    @pytest.mark.asyncio
    async def test_save_updates_existing(self, repo):
        p = PersonaProfile.create("user-2", "物流业")
        await repo.save(p)

        p2 = p.update_axes(PersonaAxes(warmth=0.9, detail=0.2, proactivity=0.8, structure=0.1))
        p2 = p2.update_rapport(RapportScore(score=0.55, interaction_count=42))
        await repo.save(p2)

        loaded = await repo.find_by_user_id("user-2")
        assert loaded is not None
        assert abs(loaded.axes.warmth - 0.9) < 1e-6
        assert loaded.rapport.interaction_count == 42
        assert abs(loaded.rapport.score - 0.55) < 1e-6

    @pytest.mark.asyncio
    async def test_delete_removes_row(self, repo):
        p = PersonaProfile.create("user-3", "零售业")
        await repo.save(p)
        assert await repo.delete("user-3") is True
        assert await repo.find_by_user_id("user-3") is None

    @pytest.mark.asyncio
    async def test_append_and_list_events(self, repo):
        await repo.append_event("user-4", "l1_infer", {"warmth": 0.7})
        events = await repo.list_recent_events("user-4", limit=10)
        assert isinstance(events, list)
        assert len(events) == 1
        assert events[0]["event_type"] == "l1_infer"
        assert events[0]["event_data"] == {"warmth": 0.7}

    @pytest.mark.asyncio
    async def test_db_failure_degrades_gracefully(self):
        """DB 不可用时保存仍可降级；读取失败不得冒充不存在。"""

        def broken_factory():
            raise OperationalError(None, None, sqlite3.OperationalError("DB down"))

        broken_repo = PersonaRepositoryImpl(redis=None, session_factory=broken_factory)
        # save 吞掉 DB 错误（缓存层为 None 时直接静默降级）
        await broken_repo.save(PersonaProfile.create("user-5", "零售业"))
        with pytest.raises(OperationalError):
            await broken_repo.find_by_user_id("user-5")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operation", ["get", "update"])
    @pytest.mark.parametrize("user_id", ["existing", "new"])
    async def test_read_failure_does_not_cold_start(
        self, repo, session_factory, operation, user_id
    ):
        original = PersonaProfile.create("existing", "零售业").update_rapport(
            RapportScore(score=0.55, interaction_count=42)
        )
        await repo.save(original)
        await repo.save(
            PersonaProfile.create("other", "物流业").update_rapport(
                RapportScore(score=0.7, interaction_count=77)
            )
        )
        calls = 0

        def flaky_factory():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OperationalError(None, None, sqlite3.OperationalError("DB down"))
            return session_factory()

        service = PersonaService.__new__(PersonaService)
        service._repo = PersonaRepositoryImpl(redis=None, session_factory=flaky_factory)
        with pytest.raises(OperationalError):
            if operation == "get":
                await service.get_persona(user_id, "通用")
            else:
                await service.update_on_message(user_id, "你好", [], "通用")

        # 失败读取后没有再次连接数据库尝试写入，也没有覆盖其他账号。
        assert calls == 1
        existing = await repo.find_by_user_id("existing")
        assert existing is not None
        assert existing.identity == original.identity
        assert existing.axes == original.axes
        assert existing.rapport == original.rapport
        assert existing.business_domain_counts == original.business_domain_counts
        other = await repo.find_by_user_id("other")
        assert other is not None
        assert other.rapport.interaction_count == 77
        assert await repo.find_by_user_id("new") is None

        # 连接恢复后仍可读取既有画像或真实首次创建，不需手工重建仓储。
        recovered = await service.get_persona(user_id, "通用")
        assert recovered.rapport.interaction_count == (42 if user_id == "existing" else 0)
        if user_id == "new":
            assert await repo.find_by_user_id("new") is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("section", "key", "bad"),
        [
            ("identity", "name", 123),
            ("identity", "business_domain", True),
            ("rapport", None, []),
            ("rapport", None, None),
            ("rapport", "interaction_count", float("inf")),
            ("rapport", "emotion_signal_count", float("inf")),
            ("rapport", "score", 10**400),
            ("axes", "warmth", float("nan")),
            ("axes", "detail", float("nan")),
            ("axes", "proactivity", float("nan")),
            ("axes", "structure", float("nan")),
            ("rapport", "score", float("nan")),
            ("rapport", "business_depth", float("nan")),
            ("business_domain_counts", "retail", "7"),
            ("business_domain_counts", "retail", None),
            ("business_domain_counts", "retail", []),
            ("business_domain_counts", "retail", {}),
            ("business_domain_counts", "retail", True),
            ("business_domain_counts", "retail", 1.5),
            ("business_domain_counts", "retail", -1),
            ("business_domain_counts", None, [[1, 2]]),
        ],
    )
    async def test_same_account_corrupt_cache_recovers(
        self, repo, session_factory, section, key, bad
    ):
        original = (
            PersonaProfile.create("existing", "零售业")
            .update_rapport(RapportScore(score=0.55, interaction_count=42))
            .increment_domain("retail")
        )
        await repo.save(original)
        cached = original.to_dict()
        if key is None:
            cached[section] = bad
        else:
            cached[section][key] = bad
        redis = MagicMock()
        redis.get.return_value = cached
        cached_repo = PersonaRepositoryImpl(redis=redis, session_factory=session_factory)

        loaded = await cached_repo.find_by_user_id("existing")

        assert loaded is not None
        assert loaded.identity == original.identity
        assert loaded.axes == original.axes
        assert loaded.rapport == original.rapport
        assert loaded.business_domain_counts == original.business_domain_counts
        redis.set.assert_called_once()
        assert redis.set.call_args.args[1]["rapport"]["interaction_count"] == 42
        persisted = await repo.find_by_user_id("existing")
        assert persisted is not None
        assert persisted.rapport == original.rapport
        assert persisted.business_domain_counts == original.business_domain_counts

        def broken_factory():
            raise OperationalError(None, None, sqlite3.OperationalError("DB down"))

        redis.reset_mock()
        broken_repo = PersonaRepositoryImpl(redis=redis, session_factory=broken_factory)
        with pytest.raises(OperationalError):
            await broken_repo.find_by_user_id("existing")
        redis.set.assert_not_called()

    @pytest.mark.asyncio
    async def test_concurrent_cold_start_returns_winner_without_replacing_it(
        self, repo, session_factory, monkeypatch
    ):
        winner = PersonaProfile.create("existing", "零售业").update_rapport(
            RapportScore(score=0.8, interaction_count=57)
        )
        redis = MagicMock()
        redis.get.return_value = None
        contender = PersonaRepositoryImpl(redis=redis, session_factory=session_factory)
        read = contender.find_by_user_id

        async def insert_between_read_and_create(user_id):
            assert await read(user_id) is None
            await repo.save(winner)
            return None

        monkeypatch.setattr(contender, "find_by_user_id", insert_between_read_and_create)
        service = PersonaService.__new__(PersonaService)
        service._repo = contender
        loaded = await service.get_persona("existing", "物流业")
        assert loaded.identity == winner.identity and loaded.rapport == winner.rapport
        persisted = await repo.find_by_user_id("existing")
        assert persisted is not None and persisted.rapport == winner.rapport
        redis.set.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "raw", ["{", "null", "[]", '{"retail":true}', '{"retail":-1}', '{"retail":"7"}']
    )
    async def test_broken_persisted_counts_never_become_a_new_profile(
        self, repo, session_factory, raw
    ):
        await repo.save(PersonaProfile.create("existing", "零售业"))
        with session_factory.begin() as db:
            db.get(PersonaProfileModel, "existing").business_domain_counts = raw
        redis = MagicMock()
        redis.get.return_value = None
        service = PersonaService.__new__(PersonaService)
        service._repo = PersonaRepositoryImpl(redis=redis, session_factory=session_factory)
        with pytest.raises(ValueError):
            await service.get_persona("existing", "通用")
        redis.set.assert_not_called()
        with session_factory() as db:
            assert db.get(PersonaProfileModel, "existing").business_domain_counts == raw
