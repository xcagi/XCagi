import json

import pytest

from tests.fixtures.solution_catalog import CUSTOMER_QUESTION as CUSTOMER_QUESTION
from tests.fixtures.solution_catalog import _semantic_fixture as _semantic_fixture


def test_semantic_plan_accepts_requirement_id_and_numbered_summary_text():
    from modstore_server.solution_manifest import parse_semantic_plan

    questions = [CUSTOMER_QUESTION]
    data = _semantic_fixture(questions)
    data["context_sources"] = [{"requirement_id": 1, "reason": "行业与规模"}]
    data["summary_steps"] = ["1. 梳理生产流程", "2. 核对工单与库存"]
    _, summary = parse_semantic_plan(questions, json.dumps(data, ensure_ascii=False))
    assert summary == (1, 2)

    data["steps"][1]["requires"] = [{"step": 1, "reason": "先完成首步"}]
    requirements, _ = parse_semantic_plan(questions, json.dumps(data, ensure_ascii=False))
    assert "前置环节：1" in requirements

    data["context_sources"] = [{"id": 1, "text": "50人工厂的完整方案约束"}]
    data["summary_steps"] = [
        {"step": 1, "action": "梳理流程", "acceptance": "流程可核对"},
        {"step": 2, "action": "核对结果", "acceptance": "结果可验收"},
    ]
    data["steps"][1]["requires"] = [1, 2]
    requirements, summary = parse_semantic_plan(questions, json.dumps(data, ensure_ascii=False))
    assert summary == (1, 2)
    assert "前置环节：1" in requirements

    invalid = _semantic_fixture(questions)
    invalid["context_sources"] = [{"requirement_id": 1, "id": 2, "reason": "冲突编号"}]
    with pytest.raises(ValueError, match="引用"):
        parse_semantic_plan(questions, json.dumps(invalid, ensure_ascii=False))

    invalid = _semantic_fixture(questions)
    invalid["context_sources"] = [{"requirement_id": 1, "unexpected": "未知字段"}]
    with pytest.raises(ValueError, match="引用"):
        parse_semantic_plan(questions, json.dumps(invalid, ensure_ascii=False))


def test_planning_prompt_shows_integer_reference_arrays():
    from modstore_server.solution_manifest import semantic_planning_messages

    prompt = semantic_planning_messages([CUSTOMER_QUESTION])[0]["content"]
    assert "sources:[1]" in prompt
    assert "requires:[1,2]" in prompt
    assert "summary_steps:[1,2,8]" in prompt
    assert "禁止输出" in prompt and "requirement_id" in prompt
