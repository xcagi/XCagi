from app.application.capability_search_rank import capability_search_score
from app.infrastructure.xiaox.tool_names import HOST_CONTRACT_READ_TOOLS
from app.infrastructure.xiaox.tool_schemas import mcp_tool_definitions


def test_natural_chinese_market_and_delivery_queries_rank_real_domains():
    query = "帮我查市场商品数量和客户交付中心统计"
    market = capability_search_score(query, "market.overview", "市场总览、商品总数、在架、待审核")
    delivery = capability_search_score(query, "delivery.overview", "客户交付中心、企业客户数量、交付统计")
    unrelated = capability_search_score(query, "inventory.query", "仓库物料库存查询")
    assert market > unrelated
    assert delivery > unrelated
    assert capability_search_score("market.overview", "market.overview", "市场总览") == 1000


def test_platform_overview_schema_has_no_model_digest_requirement():
    tools = {tool.name: tool for tool in mcp_tool_definitions(list(HOST_CONTRACT_READ_TOOLS.values()))}
    for name in HOST_CONTRACT_READ_TOOLS:
        schema = tools[name].input_schema
        assert "call_id" not in schema["required"]
        assert "schema_digest" not in schema["required"]
        assert schema["additionalProperties"] is False
    assert "schema_digest" in tools["execute_action"].input_schema["required"]



def test_task_projection_exposes_only_exact_authorized_pairs_and_keeps_search_fallback():
    from jsonschema import Draft202012Validator
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec
    from app.infrastructure.xiaox.tool_schemas import project_task_tool_definitions

    spec = get_tool_action_spec("market", "overview")
    definitions = mcp_tool_definitions()
    projected = {tool.name: tool for tool in project_task_tool_definitions(definitions, [spec])}
    read = projected["execute_read"].input_schema
    Draft202012Validator.check_schema(read)
    validator = Draft202012Validator(read)
    valid = {"tool_id": "market", "action": "overview", "params": {}}
    assert validator.is_valid(valid)
    assert not validator.is_valid({**valid, "action": "catalog_query"})
    assert not validator.is_valid({**valid, "params": {"tenant_id": "other"}})
    assert "call_id" not in read["required"] and "schema_digest" not in read["required"]
    assert "enum" not in projected["execute_action"].input_schema["properties"]["tool_id"]
    assert "schema_digest" in projected["execute_action"].input_schema["required"]
    assert "execute_read" not in {
        tool.name for tool in project_task_tool_definitions(definitions, [])
    }
    assert not next(tool for tool in definitions if tool.name == "execute_read").input_schema.get("oneOf")


def test_natural_market_question_ignores_conversational_wrappers():
    for question in ("请问市场有多少商品", "麻烦帮我查一下市场有几个商品"):
        market = capability_search_score(question, "market.overview", "市场总览、商品总数、在架")
        unrelated = capability_search_score(question, "customers.query", "查询客户档案")
        assert market > unrelated


def test_exact_identity_retains_priority():
    assert capability_search_score("MARKET.OVERVIEW", "market.overview", "市场总览") == 1000
