"""Exercise real actor, catalog, dispatch and web receipt projection."""

from unittest.mock import AsyncMock, Mock

import pytest

from app.application.ai_chat.compat import direct_reply as lane
from app.application.ai_chat.compat.models import XcagiCompatChatBody
from app.application.capability_catalog import authorized_tool_specs
from app.application.tools.internet_search import answer_with_sources
from app.application.tools.workflow_tools.dispatch import execute_registered_workflow_tool
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_external_mcp_access import desktop_owner as desktop_owner

PAIR = ("internet_search", "query")
ROW = {
    "evidence": "page",
    "fetched_at": "2026-12-27T00:00:00+00:00",
    "title": "Python docs",
    "url": "https://docs.python.org/3/library/pathlib.html",
    "excerpt": "Path.read_text returns the decoded contents of the pointed-to file.",
}


@pytest.fixture
def upstream(monkeypatch):
    token = AsyncMock(return_value="fixture")
    proxy = AsyncMock(return_value={"ok": True, "sources": [ROW]})
    monkeypatch.setattr("app.application.market_account.resolve_valid_market_access_token", token)
    monkeypatch.setattr("app.application.market_account._proxy_json", proxy)
    return token, proxy


def test_search_employee_scope_and_original_session(trusted_actor, upstream):
    actor = trusted_actor(role="admin")
    token, proxy = upstream
    for grants, allowed in [([], False), (["internet_search.query"], True)]:
        context = dict(actor.context, employee_tool_allowlist=grants)
        assert (PAIR in authorized_tool_specs(context, include_aiopen=True)) == allowed
        result = execute_registered_workflow_tool(
            *PAIR, {"query": "Python pathlib", "_runtime_context": context}
        )
        assert result["success"] is allowed, result
    token.assert_awaited_once_with(actor.session_id, allow_latest=False)
    assert proxy.await_args.kwargs["json_body"]["query"] == "Python pathlib"
    assert result["data"]["sources"][0]["url"] == ROW["url"]


def test_desktop_mirrored_owner_uses_own_search_session(desktop_owner, upstream, monkeypatch):
    from app.application.agent_orchestrator.tool_spec import build_tool_specs_v2
    from app.db.models.user import Session

    context, factory = desktop_owner
    token, proxy = upstream
    specs = build_tool_specs_v2(tool_id=PAIR[0])

    def search(allowed, **override):
        ctx = {**context, **override}
        assert (PAIR in authorized_tool_specs(ctx, specs=specs)) is allowed
        result = execute_registered_workflow_tool(*PAIR, {"query": "Python pathlib", "_runtime_context": ctx})
        assert result["success"] is allowed

    search(True)
    search(False, _local_admin_request=False)
    search(False, tenant_id=2)
    search(False, actor_id="2")
    search(False, employee_tool_allowlist=[])
    search(False, employee_id="other")
    search(False, mod_id="other")
    with monkeypatch.context() as patch:
        patch.setattr("app.application.desktop_admin_gate.is_desktop_runtime", lambda: False)
        search(False)
    with factory.begin() as db:
        db.get(Session, context["_actor_authorization"]["session_row_id"]).market_is_admin = False
    search(False)
    token.assert_awaited_once_with("desktop-owner-session", allow_latest=False)
    proxy.assert_awaited_once()


@pytest.mark.parametrize(
    "upstream_result",
    [
        {"ok": True, "sources": []},
        {"ok": False, "sources": [ROW]},
        {"ok": True, "sources": [{**ROW, "url": "javascript:void(0)"}]},
        {"ok": True, "sources": [{**ROW, "excerpt": ""}]},
        {"status_code": 429},
    ],
)
def test_empty_or_invalid_sources_fail(trusted_actor, upstream, upstream_result):
    upstream[1].return_value = upstream_result
    params = {"query": "Python pathlib", "_runtime_context": trusted_actor(role="admin").context}
    assert execute_registered_workflow_tool(*PAIR, params)["success"] is False


@pytest.mark.asyncio
async def test_search_selects_registered_tool_then_cites_evidence(
    trusted_actor, monkeypatch, upstream, local_tools
):
    actor = trusted_actor(role="admin")
    context = dict(actor.context, conversation_id="case")
    monkeypatch.setattr("app.application.agent_runtime.chat.is_offline", lambda mode: False)
    monkeypatch.setattr(
        "app.application.agent_orchestrator.chat_trace.attach_chat_trace_run", lambda p, **kw: p
    )
    responses = [
        '{"action":"internet_search","query":"pathlib read_text"}',
        '{"answer":"读取文件文本。","sources":[1]}',
    ]
    call = AsyncMock(side_effect=[{"choices": [{"message": {"content": v}}]} for v in responses])
    monkeypatch.setattr(lane.PersonaLlmClient, "chat_completion", call)
    progress = []
    result = await lane.direct_reply(
        Mock(),
        XcagiCompatChatBody(message="联网搜索 pathlib read_text", source="pro", mode="online"),
        context,
        on_read=progress.append,
    )
    assert result and ROW["url"] in result["response"], result
    assert "正在联网搜索" in progress
    assert upstream[1].await_args.kwargs["json_body"]["query"] == "pathlib read_text"
    assert result["data"]["search_run_id"]


@pytest.mark.asyncio
async def test_fabricated_citation_is_not_accepted():
    client = Mock(
        chat_completion=AsyncMock(
            return_value={"choices": [{"message": {"content": '{"answer":"test","sources":[2]}'}}]}
        )
    )
    result = await answer_with_sources({"result": {"data": {"sources": [ROW]}}}, "query", client)
    assert not result["success"]


def test_observation_must_match_original_request_and_site():
    from app.application.tools.platform_read import valid_observation

    q = "pathlib site:docs.python.org"
    data = {"sources": [{**ROW, "id": 1}], "query": q}
    output = {"success": True, "data": data}
    assert valid_observation(*PAIR, {"query": q}, output)
    assert not valid_observation(*PAIR, {"query": "something else"}, output)
    data["sources"][0]["url"] = "https://docs.python.org.other.example/a"
    assert not valid_observation(*PAIR, {"query": q}, output)


@pytest.mark.parametrize(("code","expected"),[
    ("provider_timeout","search_provider_timeout"),
    ("provider_unavailable","search_provider_unavailable"),
    ("provider_invalid_response","search_provider_invalid_response"),
    ("provider_rejected","search_provider_rejected"),
    ("provider_rate_limited","search_provider_rate_limited"),
    ("provider_unknown_response","search_provider_unknown_response"),
    ("provider_mixed_outcomes","search_provider_mixed_outcomes"),
    ("no_candidates","search_no_candidates"),
    ("no_matching_sources","search_no_matching_sources"),
    ("no_attributable_passage","search_no_attributable_passage"),
    ("search_timeout","search_timeout"),
    ("evidence_budget_exhausted","search_evidence_budget_exhausted"),
])
def test_failure_category_survives_real_tool_dispatch(trusted_actor, upstream, code, expected):
    upstream[1].return_value={"ok":False,"error":code,"sources":[ROW],"web_error":"upstream secret detail"}
    result=execute_registered_workflow_tool(*PAIR,{"query":"public museum pottery catalogue","_runtime_context":trusted_actor(role="admin").context})
    assert not result["success"] and result["error_code"]==expected
    assert "upstream secret detail" not in str(result)


def test_bad_first_candidate_does_not_hide_valid_later_evidence(trusted_actor, upstream):
    upstream[1].return_value={"ok":True,"sources":[{"url":"https://another.example/result","excerpt":"wrong domain"},ROW]}
    result=execute_registered_workflow_tool(*PAIR,{"query":"Python pathlib site:docs.python.org","max_results":1,"_runtime_context":trusted_actor(role="admin").context})
    assert result["success"] and result["data"]["sources"][0]["url"]==ROW["url"]


@pytest.mark.parametrize(("query", "title", "excerpt", "ok"), [
    ("ceramic kiln temperature calibration", "Ceramic kiln temperature calibration",
     "Ceramic kiln sales and installation.", False),
    ("ceramic kiln temperature calibration", "Ceramic firing guide",
     "Kiln temperature calibration is required before ceramic firing.", True),
    ("Python pathlib", "Python documentation", "pathlib represents filesystem paths.", True),
    ("weather station Sensor.read", "Weather station Sensor documentation", "read is a method of Sensor.", True),
    ("weather station Sensor.read", "Station overview", "read the weather report.", False),
    ("Ｃ＋＋", "Language notes", "C++ supports templates.", True),
    ("Ｃ＋＋", "Language notes", "C# supports interfaces.", False),
    ("海洋 pH", "Ocean acidity and pH", "海洋环境监测记录 pH。", True),
    ("café préparation", "Café guide", "La préparation du café nécessite de l’eau.", True),
])
def test_legacy_market_passage_gate(trusted_actor, upstream, query, title, excerpt, ok):
    from app.application.tools.internet_search import valid_search

    source = {**ROW, "title":title, "excerpt":excerpt, "url":"https://example.org/guide"}
    upstream[1].return_value={"ok":True,"sources":[source]}
    result=execute_registered_workflow_tool(*PAIR,{"query":query,"_runtime_context":trusted_actor(role="admin").context})
    assert result["success"] is ok, result
    persisted={"query":query,"sources":[{**source,"id":1}]}
    assert valid_search({"query":query},persisted) is ok
    if not ok:
        assert result["error_code"]=="search_no_attributable_passage"
        assert excerpt not in str(result)


def test_provider_http_rejection_is_not_local_session_denial(trusted_actor, upstream):
    upstream[1].return_value={"ok":False,"error":"provider_rejected","provider_outcomes":
                              ["provider_rejected","no_candidates","raw private payload"],"sources":[]}
    result=execute_registered_workflow_tool(*PAIR,{"query":"maritime public archives","_runtime_context":trusted_actor(role="admin").context})
    assert result["error_code"] == "search_provider_rejected"
    assert result["provider_outcomes"] == ["no_candidates","provider_rejected"]
    assert "raw private payload" not in str(result)



def test_success_preserves_only_safe_provider_observations(trusted_actor, upstream):
    upstream[1].return_value={"ok":True,"sources":[ROW],"provider_outcomes":
                              ["no_candidates","provider_timeout","unsafe raw detail"]}
    result=execute_registered_workflow_tool(*PAIR,{"query":"Python pathlib","_runtime_context":trusted_actor(role="admin").context})
    assert result["success"] and result["data"]["provider_outcomes"] == ["no_candidates","provider_timeout"]
    assert "unsafe raw detail" not in str(result)
