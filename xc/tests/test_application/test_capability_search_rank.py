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
        assert "call_id" in schema["required"]
        assert "schema_digest" not in schema["required"]
        assert schema["additionalProperties"] is False
    assert "schema_digest" in tools["execute_action"].input_schema["required"]
