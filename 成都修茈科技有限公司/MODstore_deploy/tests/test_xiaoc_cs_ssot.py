"""小C 客服 SSOT：人设与管理端 persy 知识库检索。"""

from __future__ import annotations

from unittest.mock import patch

import pytest


@pytest.fixture
def sqlite_identity_sessions(tmp_path, monkeypatch):
    import importlib
    from pathlib import Path

    from sqlalchemy import create_engine, event
    from sqlalchemy.engine import Engine
    from sqlalchemy.orm import sessionmaker

    from modstore_server.models import PlanTemplate, User, UserPlan

    # Load the real host SAVEPOINT owner used when both applications coexist.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "xc"))
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "0")
    host_db = importlib.import_module("app.db")
    assert event.contains(Engine, "savepoint", host_db._begin_sqlite_transaction_before_savepoint)
    engine = create_engine(f"sqlite:///{tmp_path / 'identity.db'}", connect_args={"timeout": 30})
    sessions = sessionmaker(bind=engine)
    for model in (User, PlanTemplate, UserPlan):
        model.__table__.create(engine)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA journal_mode").scalar_one() == "delete"
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 30000
    with sessions.begin() as db:
        db.add(User(id=1, username="identity-owner", password_hash="test-only"))
        db.add(PlanTemplate(id="identity-plan", name="Identity fixture"))
        db.flush()
        db.add(UserPlan(user_id=1, plan_id="identity-plan", is_active=True))
    try:
        yield sessions
    finally:
        engine.dispose()


class TestXiaocPersona:
    def test_admin_prompt_is_xiaoc(self):
        from modstore_server.xiaoc_cs_ssot import xiaoc_system_prompt

        text = xiaoc_system_prompt(mode="admin")
        assert "小C" in text
        assert "数字管家" in text
        assert "导航" in text
        assert "权限契约" in text

    def test_corp_prompt_is_xiaoc_not_legacy_name(self):
        from modstore_server.xiaoc_cs_ssot import xiaoc_system_prompt

        text = xiaoc_system_prompt(mode="corp")
        assert "小C" in text
        assert "小茈" not in text
        assert "官网" in text
        assert "禁止" in text

    def test_permission_policy_external_no_tools(self):
        from modstore_server.xiaoc_cs_ssot import permission_policy

        p = permission_policy(mode="external")
        assert p["auth"] == "none"
        assert p["tools"]["navigate"] is False
        assert p["tools"]["enhance_current_page"] is False
        assert p["knowledge"]["read_persy"] is True
        assert p["knowledge"]["write_persy"] is False

    def test_permission_policy_admin_has_tools(self):
        from modstore_server.xiaoc_cs_ssot import (
            INTERNAL_DATASET_ID,
            PUBLIC_DATASET_ID,
            permission_policy,
        )

        p = permission_policy(mode="admin")
        assert p["tools"]["navigate"] is True
        assert p["tools"]["enhance_current_page"] is True
        assert p["tools"]["wallet_pay"] is False
        assert p["tools"]["get_my_account_snapshot"] is True
        assert p["tools"]["get_ops_update_brief"] is True
        names = p["limits"]["tool_names"]
        assert "get_my_tickets" in names
        assert "get_ops_update_brief" in names
        assert "查询他人账户/订单/工单" in p["denied"]
        kn = p["knowledge"]["datasets"]
        assert PUBLIC_DATASET_ID in kn["read"]
        assert INTERNAL_DATASET_ID in kn["read"]
        assert PUBLIC_DATASET_ID in kn["write"]
        assert INTERNAL_DATASET_ID in kn["write"]

    def test_kb_isolation_corp_public_only(self):
        from unittest.mock import patch

        from modstore_server.xiaoc_cs_ssot import (
            INTERNAL_DATASET_ID,
            PUBLIC_DATASET_ID,
            dataset_allowed_for_mode,
            knowledge_block_for_query,
            permission_policy,
            retrieve_knowledge_for_mode,
        )

        ext = permission_policy(mode="corp")
        assert ext["knowledge"]["datasets"]["read"] == [PUBLIC_DATASET_ID]
        assert INTERNAL_DATASET_ID not in ext["knowledge"]["datasets"]["read"]
        assert dataset_allowed_for_mode(INTERNAL_DATASET_ID, mode="corp") is False
        assert dataset_allowed_for_mode("user_acme", mode="admin") is False

        corp_calls: list[str] = []
        admin_calls: list[str] = []

        def _corp_retrieve(query, *, dataset_id, top_k=5):
            corp_calls.append(dataset_id)
            return [{"text": "public-hit", "source": "faq.md"}]

        def _admin_retrieve(query, *, dataset_id, top_k=5):
            admin_calls.append(dataset_id)
            return [{"text": f"hit-{dataset_id}", "source": "t.md"}]

        with patch(
            "modstore_server.xiaoc_cs_ssot.retrieve_dataset_knowledge",
            side_effect=_corp_retrieve,
        ):
            corp_chunks = retrieve_knowledge_for_mode("报价", mode="external", top_k=4)
        with patch(
            "modstore_server.xiaoc_cs_ssot.retrieve_dataset_knowledge",
            side_effect=_corp_retrieve,
        ):
            block = knowledge_block_for_query("报价", mode="corp", top_k=4)

        with patch(
            "modstore_server.xiaoc_cs_ssot.retrieve_dataset_knowledge",
            side_effect=_admin_retrieve,
        ):
            admin_chunks = retrieve_knowledge_for_mode("报价", mode="admin", top_k=4)

        assert set(corp_calls) == {PUBLIC_DATASET_ID}
        assert INTERNAL_DATASET_ID not in corp_calls
        assert all(c.get("dataset_id") == PUBLIC_DATASET_ID for c in corp_chunks)
        assert admin_calls == [PUBLIC_DATASET_ID, INTERNAL_DATASET_ID]
        assert {c.get("dataset_id") for c in admin_chunks} == {
            PUBLIC_DATASET_ID,
            INTERNAL_DATASET_ID,
        }
        assert "公开库" in block
        assert "内部库" not in block


def test_public_knowledge_never_quotes_historical_prices():
    from modstore_server.xiaoc_cs_ssot import knowledge_block_for_query

    chunks = [
        {"text": "Normal 9800，旧版报价", "source": "faq.md"},
        {"text": "旧售价 ¥9800", "source": "faq.md"},
        {"text": "支持在企业电脑上安装", "source": "deployment.md"},
    ]
    with patch("modstore_server.xiaoc_cs_ssot.retrieve_knowledge_for_mode", return_value=chunks):
        public = knowledge_block_for_query("部署价格", mode="corp")
        admin = knowledge_block_for_query("部署价格", mode="admin")
    assert "9800" not in public and "企业电脑" in public
    assert "不作为现行价格" in public
    assert "9800" in admin  # Historical records remain available for authorized audit.


class TestKnowledgeFormat:
    def test_format_knowledge_block(self):
        from modstore_server.xiaoc_cs_ssot import format_knowledge_block

        block = format_knowledge_block([{"text": "会员可按年付费", "source": "faq.md"}])
        assert "persy-knowledge" in block
        assert "会员可按年付费" in block
        assert "faq.md" in block

    def test_format_empty(self):
        from modstore_server.xiaoc_cs_ssot import format_knowledge_block

        assert format_knowledge_block([]) == ""


class TestRetrieve:
    def test_retrieve_prefers_http(self):
        from modstore_server.xiaoc_cs_ssot import retrieve_persy_knowledge

        fake = [{"text": "报价需定制", "source": "pricing"}]
        with patch(
            "modstore_server.xiaoc_cs_ssot._http_retrieve",
            return_value=fake,
        ) as http_m:
            with patch(
                "modstore_server.xiaoc_cs_ssot._local_retrieve",
                return_value=[{"text": "local"}],
            ) as local_m:
                out = retrieve_persy_knowledge("报价多少")
        assert out == fake
        http_m.assert_called_once()
        local_m.assert_not_called()

    def test_retrieve_falls_back_local(self):
        from modstore_server.xiaoc_cs_ssot import retrieve_persy_knowledge

        with patch(
            "modstore_server.xiaoc_cs_ssot._http_retrieve",
            return_value=[],
        ):
            with patch(
                "modstore_server.xiaoc_cs_ssot._local_retrieve",
                return_value=[{"text": "local-hit"}],
            ):
                out = retrieve_persy_knowledge("怎么上手")
        assert out == [{"text": "local-hit"}]

    def test_last_user_text(self):
        from modstore_server.xiaoc_cs_ssot import last_user_text

        assert (
            last_user_text(
                [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": "第一问"},
                    {"role": "assistant", "content": "答"},
                    {"role": "user", "content": "第二问"},
                ]
            )
            == "第二问"
        )


class TestVisitorIdentity:
    def test_guest_and_format(self):
        from modstore_server.xiaoc_cs_ssot import (
            format_visitor_block,
            identity_from_guest,
            sanitize_visitor_id,
        )

        assert sanitize_visitor_id("bad") == ""
        assert sanitize_visitor_id("v_abcdefgh") == "v_abcdefgh"
        ident = identity_from_guest(visitor_id="v_abcdefgh", visitor_label="小张")
        block = format_visitor_block(ident)
        assert "当前对话对象" in block
        assert "kind=guest" in block
        assert "小张" in block
        assert "v_abcdefgh" in block

    def test_user_masks_email(self):
        from types import SimpleNamespace

        from modstore_server.xiaoc_cs_ssot import (
            format_visitor_block,
            identity_from_user,
            mask_email,
        )

        assert mask_email("ab@x.com") == "a*@x.com"
        assert mask_email("alice@example.com").startswith("a***e@")
        user = SimpleNamespace(id=42, username="alice", email="alice@example.com")
        ident = identity_from_user(user, source="butler", membership_tier="VIP+")
        block = format_visitor_block(ident)
        assert "kind=user" in block
        assert "user_id=42" in block
        assert "alice" in block
        assert "会员=VIP+" in block
        assert "alice@example.com" not in block

    def test_admin_enterprise_and_plan_from_db(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from modstore_server.xiaoc_cs_ssot import (
            format_visitor_block,
            resolve_user_identity,
        )

        user = SimpleNamespace(
            id=9,
            username="boss",
            email="boss@x.com",
            is_admin=True,
            is_enterprise=True,
        )
        plan_row = SimpleNamespace(plan_id="plan_enterprise", id=1)
        q = MagicMock()
        q.filter.return_value.order_by.return_value.first.return_value = plan_row
        db = MagicMock()
        db.query.return_value = q
        ident = resolve_user_identity(user, db=db, source="butler")
        block = format_visitor_block(ident)
        assert ident.account_role == "admin"
        assert ident.membership == "svip"
        assert "角色=管理员" in block
        assert "会员=svip" in block
        assert "套餐=plan_enterprise" in block

    def test_free_user_is_ordinary(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from modstore_server.xiaoc_cs_ssot import (
            format_visitor_block,
            resolve_user_identity,
        )

        user = SimpleNamespace(
            id=3, username="newbie", email="", is_admin=False, is_enterprise=False
        )
        q = MagicMock()
        q.filter.return_value.order_by.return_value.first.return_value = None
        db = MagicMock()
        db.query.return_value = q
        nested = MagicMock()
        db.begin_nested.return_value = nested
        ident = resolve_user_identity(user, db=db, source="market_cs")
        block = format_visitor_block(ident)
        assert ident.membership == "普通用户"
        assert "会员=普通用户" in block
        assert "角色=" not in block
        nested.commit.assert_called_once()

    def test_active_plan_query_failure_uses_savepoint(self):
        """套餐查询失败时回滚 SAVEPOINT，返回空串，不向外抛。"""
        from unittest.mock import MagicMock

        from modstore_server.xiaoc_cs_ssot import active_plan_id_for_user

        db = MagicMock()
        nested = MagicMock()
        db.begin_nested.return_value = nested
        db.query.side_effect = RuntimeError("column user_plans.auto_renew does not exist")
        assert active_plan_id_for_user(db, 61) == ""
        nested.rollback.assert_called_once()
        nested.commit.assert_not_called()

    def test_sqlite_identity_read_allows_concurrent_commit_then_request_write(
        self, sqlite_identity_sessions
    ):
        from threading import Event, Thread, current_thread

        from sqlalchemy import event

        from modstore_server.models import User
        from modstore_server.xiaoc_cs_ssot import active_plan_id_for_user

        sessions = sqlite_identity_sessions
        committing = Event()
        errors = []
        worker_name = "identity-background-writer"

        def before_commit(_connection):
            if current_thread().name == worker_name:
                committing.set()

        def write_background():
            try:
                with sessions.begin() as db:
                    db.add(User(username="identity-background", password_hash="test-only"))
                    db.flush()
            except Exception as exc:
                errors.append(exc)

        engine = sessions.kw["bind"]
        event.listen(engine, "commit", before_commit)
        worker = Thread(target=write_background, name=worker_name)
        try:
            with sessions() as db:
                # The real chat path resolves identity before both message and session handling.
                assert active_plan_id_for_user(db, 1) == "identity-plan"
                assert active_plan_id_for_user(db, 1) == "identity-plan"
                worker.start()
                try:
                    assert committing.wait(5), errors
                    db.add(User(username="identity-foreground", password_hash="test-only"))
                    db.flush()
                    db.commit()
                finally:
                    db.rollback()
                    worker.join(5)
        finally:
            event.remove(engine, "commit", before_commit)
        assert not worker.is_alive()
        assert errors == []
        with sessions() as db:
            assert {row.username for row in db.query(User).all()} == {
                "identity-owner",
                "identity-background",
                "identity-foreground",
            }

    @pytest.mark.parametrize("missing_table", [False, True])
    def test_sqlite_identity_read_preserves_callers_uncommitted_write(
        self, sqlite_identity_sessions, missing_table
    ):
        from modstore_server.models import User, UserPlan
        from modstore_server.xiaoc_cs_ssot import active_plan_id_for_user

        sessions = sqlite_identity_sessions
        if missing_table:
            UserPlan.__table__.drop(sessions.kw["bind"])
        with sessions() as db:
            pending = User(username="identity-uncommitted", password_hash="test-only")
            db.add(pending)
            db.flush()
            user_id = pending.id
            assert active_plan_id_for_user(db, 1) == ("" if missing_table else "identity-plan")
            assert db.in_transaction()
            assert db.get(User, user_id) is pending
            with sessions() as observer:
                assert observer.get(User, user_id) is None
            db.rollback()
        with sessions() as observer:
            assert observer.get(User, user_id) is None

    def test_sqlite_identity_read_flushes_staged_plan_without_committing(
        self, sqlite_identity_sessions
    ):
        from modstore_server.models import PlanTemplate, UserPlan
        from modstore_server.xiaoc_cs_ssot import active_plan_id_for_user

        sessions = sqlite_identity_sessions
        with sessions.begin() as db:
            db.add(PlanTemplate(id="identity-staged", name="Staged identity fixture"))
        with sessions(autoflush=False) as db:
            pending = UserPlan(user_id=1, plan_id="identity-staged", is_active=True)
            db.add(pending)
            assert pending.id is None
            assert active_plan_id_for_user(db, 1) == "identity-staged"
            assert pending.id is not None
            with sessions() as observer:
                assert observer.query(UserPlan).filter_by(plan_id="identity-staged").count() == 0
            db.rollback()
        with sessions() as observer:
            assert observer.query(UserPlan).filter_by(plan_id="identity-staged").count() == 0


class TestButlerUsesSsot:
    def test_build_corp_messages_uses_xiaoc(self):
        from modstore_server.agent_butler_api import (
            ButlerMessageDTO,
            CorpChatDTO,
            _build_corp_messages,
        )

        with patch(
            "modstore_server.xiaoc_cs_ssot.knowledge_block_for_query",
            return_value="【管理端知识库·persy-knowledge】\n1. 测试摘录",
        ):
            msgs = _build_corp_messages(
                CorpChatDTO(
                    messages=[ButlerMessageDTO(role="user", content="你们做什么")],
                    page_id="index",
                    visitor_id="v_testguest01",
                    visitor_label="小李",
                )
            )
        assert msgs[0]["role"] == "system"
        assert "小C" in msgs[0]["content"]
        assert "persy-knowledge" in msgs[0]["content"]
        assert "当前对话对象" in msgs[0]["content"]
        assert "小李" in msgs[0]["content"]
        assert "v_testguest01" in msgs[0]["content"]

    def test_solutions_uses_public_xiaox_advisor_without_elevating_access(self):
        from modstore_server.agent_butler_api import (
            ButlerMessageDTO,
            CorpChatDTO,
            _build_corp_messages,
        )
        from modstore_server.xiaoc_cs_ssot import (
            INTERNAL_DATASET_ID,
            PUBLIC_DATASET_ID,
            permission_policy,
        )

        with patch(
            "modstore_server.xiaoc_cs_ssot.knowledge_block_for_query",
            return_value="",
        ) as knowledge:
            msgs = _build_corp_messages(
                CorpChatDTO(
                    messages=[ButlerMessageDTO(role="user", content="帮我开通企业")],
                    page_id="solutions",
                )
            )
        assert "企业解决方案架构师小X" in msgs[0]["content"]
        assert "不要求客户判断技术实现" in msgs[0]["content"]
        assert "严禁生成" in msgs[0]["content"]
        assert "需求审核码不是企业邀请码" in msgs[0]["content"]
        knowledge.assert_called_once_with("帮我开通企业", mode="corp")
        policy = permission_policy(mode="corp_advisor")
        assert policy["knowledge"]["datasets"]["read"] == [PUBLIC_DATASET_ID]
        assert INTERNAL_DATASET_ID not in policy["knowledge"]["datasets"]["read"]

    def test_build_messages_injects_logged_in_user(self):
        from types import SimpleNamespace

        from modstore_server.agent_butler_api import (
            ButlerChatDTO,
            ButlerMessageDTO,
            _build_messages,
        )

        user = SimpleNamespace(id=7, username="bob", email="bob@x.com")
        with patch(
            "modstore_server.xiaoc_cs_ssot.knowledge_block_for_query",
            return_value="",
        ):
            msgs = _build_messages(
                ButlerChatDTO(
                    messages=[ButlerMessageDTO(role="user", content="你好")],
                    page_context="当前页面: 首页",
                ),
                "当前页面: 首页",
                user=user,
            )
        assert "当前对话对象" in msgs[0]["content"]
        assert "kind=user" in msgs[0]["content"]
        assert "bob" in msgs[0]["content"]
        assert "user_id=7" in msgs[0]["content"]


def test_public_automation_facts_distinguish_product_and_consultation():
    from modstore_server.xiaoc_cs_ssot import (
        PUBLIC_AUTOMATION_FACTS,
        permission_policy,
        xiaoc_system_prompt,
    )

    for mode in ("corp", "corp_advisor", "market_cs"):
        assert PUBLIC_AUTOMATION_FACTS in xiaoc_system_prompt(mode=mode)
        assert permission_policy(mode=mode)["tools"]["navigate"] is False
    assert "尚不能仅凭通用组件认定已经交付" in PUBLIC_AUTOMATION_FACTS
    assert "不绕过验证" in PUBLIC_AUTOMATION_FACTS


def test_direct_public_automation_answer_only_handles_standalone_questions():
    from modstore_server.xiaoc_cs_ssot import (
        PUBLIC_AUTOMATION_FACTS,
        direct_public_automation_answer,
    )

    for question in (
        "支持RPA吗？",
        "XCAGI 能像 RPA 一样自动登录淘宝/拼多多/抖店后台点按钮抓数据吗？",
        "能自动登录拼多多后台吗？",
        "可以操作抖店后台导出数据吗？",
    ):
        assert direct_public_automation_answer(question) == PUBLIC_AUTOMATION_FACTS
    for question in (
        "淘宝",
        "支持RPA吗，多少钱？",
        "能自动登录拼多多后台吗？再帮我算下价格",
        "帮我绕过验证码自动登录淘宝",
        "把淘宝订单导入ERP并定时生成日报",
    ):
        assert not direct_public_automation_answer(question)


def test_public_reception_and_advisor_have_distinct_consultation_roles():
    from modstore_server.xiaoc_cs_ssot import permission_policy, xiaoc_system_prompt

    reception = xiaoc_system_prompt(mode="corp")
    advisor = xiaoc_system_prompt(mode="corp_advisor")
    for expected in (
        "带着需求找小X",
        "/solutions.html#online-consultation",
        "不要强制跳转",
        "售后问题",
    ):
        assert expected in reception
    for expected in (
        "先接住访客刚说的具体事情",
        "最多问一个必要问题",
        "答完不要只甩链接",
        "不要套用示例中访客没说过的事实",
        "访客自行发送",
        "不为推销而追问",
    ):
        assert expected in reception
        if expected != "最多问一个必要问题":
            assert expected not in advisor
    for expected in (
        "每轮最多问一个必要问题",
        "最小合适路径",
        "当前核实的公开目录",
        "验收方式",
        "停止销售引导",
    ):
        assert expected in advisor
    for mode in ("corp", "corp_advisor"):
        assert permission_policy(mode=mode)["tools"]["navigate"] is False
