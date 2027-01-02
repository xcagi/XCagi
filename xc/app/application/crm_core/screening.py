"""Screen only operator-designated, verified inbound inquiries. No transport or outreach."""

from typing import Literal
from unicodedata import normalize

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.application.agent_runtime.conversation_attachments import matches_stored_step
from app.application.tools.mcp import input_grants
from app.application.tools.mcp.external_access import list_external_mcp
from app.domain.task_lifecycle.control import SessionBook, TaskLifecycleError
from app.domain.task_lifecycle.runtime_receipts import receipt_read_complete
from app.infrastructure.xiaox.binding import XiaoxBindingError, XiaoxBindingStore

from .inputs import CrmError, digest


class Inquiry(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    record_id: str = Field(min_length=1, max_length=128)
    industry: str = Field(min_length=1, max_length=80)
    company: str = Field(min_length=1, max_length=255)
    request: str = Field(min_length=1, max_length=200)
    event: Literal["information", "demo", "quotation", "purchase"]
    inquiry_ref: str | None = Field(default=None, min_length=1, max_length=100)
    contact_requested: bool = False
    do_not_contact: bool = False


def _inquiry(actor, industry, run_id, call_id):
    store = XiaoxBindingStore()
    binding = store.get(run_id)
    run, ledger, context = binding.run, binding.metadata, binding.context
    if (
        context.get("_actor_authorization") != actor
        or context.get("employee_id")
        or run.status not in ("running", "completed")
        or ledger.get("close_reason") in ("cancelled", "revoked")
        or (run.status == "running" and ledger.get("revoked"))
        or store.repository.latest_task_control(run_id) is not None
    ):
        raise CrmError("原任务不属于当前账号或已失效", 403)
    store._validate_authority(run, ledger, read_only=True)
    call = ledger["calls"][call_id]
    if (
        call["generation"] != ledger["generation"]
        or call.get("read_only") is not True
        or call["state"] != "completed"
        or call["params"].get("industry") != industry
    ):
        raise CrmError("询盘不属于当前账号、行业或有效任务", 403)
    child = store.repository.get(call["child_run_id"])
    if (
        call["receipt"].get("reconciliation_required") is not False
        or not receipt_read_complete(call)
        or not matches_stored_step(child, run, call)
    ):
        raise CrmError("询盘缺少原始核验回执", 409)
    output = child.tool_calls[0].output
    tool, action = call["tool_id"], call["action"]
    directory = list_external_mcp(context, {"query": industry})["data"]
    sources = [s for s in directory["services"] if s["tool_id"] == tool]
    if len(sources) != 1:
        raise CrmError("来源缺失或不唯一", 403)
    source = sources[0]
    service = source["service_id"]
    if (
        service not in directory["matched_service_ids"]
        or source["access_level"] != "authorized_read_only"
        or action not in source.get("lead_read_tools", ())
        or service != input_grants.server_service_id(output["server"])
        or output["tool"] != action
        or not input_grants.live_input_allowed(context, tool, action)
    ):
        raise CrmError("来源没有当前行业询盘的只读授权", 403)
    data = output.get("structured_content", output.get("structuredContent"))
    if output.get("structuredContent", data) != data or output.get("success") is not True:
        raise CrmError("询盘内容不一致", 409)
    row = Inquiry.model_validate(data)
    if row.industry != industry or row.do_not_contact:
        raise CrmError("行业不符或客户拒绝联系", 409)
    return service, action, row


_BOOK = "crm.lead_screening"


def read_screening(crm, identity, actor):
    saved = SessionBook(crm.db).get(_BOOK, str(crm.tenant_id), identity)
    if saved.get("id") != identity:
        raise CrmError("筛选记录不存在", 404)
    service, action, row = _verified(actor, saved["industry"], saved["run_id"], saved["call_id"])
    if (digest([service, row.record_id]) != identity or action != saved["action"]
            or row.event != saved["event"] or row.contact_requested != saved["contact_requested"]):
        raise CrmError("询盘与原始回执不一致", 409)
    lead = crm.get_record("leads", saved["lead_id"])
    obs = crm.get_record("followups", saved["followup_id"])
    if (
        obs["lead_id"] != lead["id"]
        or (saved["opportunity_id"] and obs["opportunity_id"] != saved["opportunity_id"])
        or lead["source"] != saved["lead_source"]
    ):
        raise CrmError("线索与筛选记录不一致", 409)
    if obs["opportunity_id"]:
        deal = crm.get_record("opportunities", obs["opportunity_id"])
        if deal["lead_id"] != lead["id"] or deal["customer_id"] != lead["customer_id"]:
            raise CrmError("商机与线索不一致", 409)
    return {**saved, "opportunity_id": obs["opportunity_id"]}


def _verified(actor, industry, run_id, call_id):
    try:
        return _inquiry(actor, industry, run_id, call_id)
    except (XiaoxBindingError, ValidationError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise CrmError("缺少有效的结构化询盘或任务绑定", 409) from exc


def screen_lead(crm, actor, industry, run_id, call_id):
    service, action, row = _verified(actor, industry, run_id, call_id)
    # A source record is immutable. Only the same company-issued reference can join channels.
    source_key = digest([service, row.record_id])
    tenant, book = str(crm.tenant_id), SessionBook(crm.db)
    level = {"information": "low", "demo": "medium", "quotation": "high", "purchase": "high"}[
        row.event
    ]
    with crm.db.begin_nested():
        try:
            prior = book.claim_key(_BOOK, tenant, source_key, digest(row.model_dump()), source_key)
            if prior:
                return read_screening(crm, prior, actor)
            if row.inquiry_ref:
                company = " ".join(normalize("NFKC", row.company).split()).casefold()
                key = digest([industry, company, row.inquiry_ref])
                prior = book.claim_key(
                    _BOOK,
                    tenant,
                    "ref:" + key,
                    digest([row.request, row.event, row.contact_requested]),
                    source_key,
                )
        except TaskLifecycleError as exc:
            raise CrmError("同一询盘存在冲突，请核对原始来源", 409) from exc
        if prior:
            existing = read_screening(crm, prior, actor)
            lead = {"id": existing["lead_id"], "source": existing["lead_source"]}
        else:
            lead = crm.create(
                "leads",
                {
                    "name": row.request,
                    "company": row.company,
                    "source": service if len(service) <= 100 else "mcp:" + digest(service),
                },
            )
        observation = crm.create(
            "followups",
            {
                "lead_id": lead["id"],
                "content": f"{industry} · {service} · {row.record_id} · {row.event} ({level}) · {row.request}",
            },
        )
        deal_id = observation["opportunity_id"]
        if level == "high" and not deal_id:
            deal_id = crm.convert_lead(lead["id"], {})["opportunity"]["id"]
        saved = {
            "id": source_key,
            "lead_id": lead["id"],
            "followup_id": observation["id"],
            "opportunity_id": deal_id,
            "industry": industry,
            "lead_source": lead["source"],
            "service_id": service,
            "action": action,
            "record_id": row.record_id,
            "run_id": run_id,
            "call_id": call_id,
            "intent": level,
            "event": row.event,
            "contact_requested": row.contact_requested,
            "customer_contact_authorized": False,
        }
        book.put(_BOOK, tenant, source_key, saved)
        return read_screening(crm, source_key, actor)
