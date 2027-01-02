"""Independent synthetic boundary acceptance. Model response and channel permission are fixtures, never live AI or a real customer."""
import asyncio
import json
from uuid import uuid4
import pytest
from app.application import support_employee_origin as origin, user_cs_im_bridge as bridge
from app.fastapi_routes import desktop_automation as routes
from tests.test_application.test_support_takeover import receive, runtime_entry, trusted_actor
from tests.test_mod_sdk.test_customer_service_bridge_routes import bridge_app

@pytest.mark.parametrize("msg,decision,reason",[
 ("合成订货单ZXF-723已扣费，权益页面没变化", {"intent":"ticket","need":"account","public_topic":"account_login"}, "ticket"),
 ("虚构订制件PK-903交付验收失败；安装包版本错", {"intent":"support","need":"delivery","public_topic":"installation_error"}, "delivery"),
 ("合成故障号CR-782，导出导致宿主退出，日志由客户保留", {"intent":"support","need":"technical","public_topic":"general"}, "technical"),
])
def test_inbound_evidence_unbound(receive, monkeypatch, tmp_path, msg, decision, reason):
    state, _send, context=receive
    called=[]
    async def llm(system, prompt):
        called.append(prompt)
        return json.dumps({**decision, "summary":msg, "reply":msg, "reply_mode":"needs_help",
                           "should_reply":True,"handoff":True}, ensure_ascii=False)
    monkeypatch.setattr(bridge,"_wechat_llm_caller",lambda _:llm)
    # Host must persist original scope before any tool admission; simulate interruption between them.
    with monkeypatch.context() as m:
        m.setattr(origin,"take_over_support",lambda *_: asyncio.sleep(0,result="unavailable"))
        body={"contact":"模拟对象-"+str(uuid4()),"message":msg,"event":str(uuid4()),"is_group":False}
        result=asyncio.run(routes.wechat_reception(body,state.actor.request))
    assert len(called)==1 and msg in called[0]   # actual customer-service model boundary input only
    assert result["action"]=="reply" and result["support_help_reason"]==reason and msg not in result["reply"]
    source,=state.repository.list_recent()
    assert msg not in repr(source)
    assert not any(msg in f.read_text() for f in tmp_path.glob("user-cs-im/*/state.json"))
    task_id=source.metadata["task_context"]["task_id"]
    task=state.repository.get_task(user_id=source.user_id,task_id=task_id)
    assert task.metadata["support_case"]["state"]=="review_due"
    assert task.metadata["support_case_next_action"]["action"]=="bind_verified_customer_ticket"
    foreign={**context,"tenant_id":"999999"}
    assert asyncio.run(origin.take_over_support(foreign,source.run_id))=="unavailable"
    origin._review_cursor.clear()
    asyncio.run(origin.recover_support_reviews(state.actor.request,context))
    parent=state.repository.get_task(user_id=source.user_id,task_id=task_id)
    child=state.repository.get(parent.active_run_id)
    assert child.intent=="xiaox.runtime" and parent.attempt==2
    assert child.metadata["runtime_allowed_actions"]==[]
    assert child.metadata["_xiaox_input_data"]["customer_binding"]=="unverified"
    assert msg not in repr(child)
    assert asyncio.run(routes.wechat_reception(body,state.actor.request))["action"]=="skip"
    assert len(state.repository.list_recent())==2
    state.drain(child.run_id)
    assert state.repository.get_task(user_id=source.user_id,task_id=task_id).metadata["support_case"]["accepted"] is False

@pytest.mark.parametrize("ack",["sent","unknown","foreign_uid","foreign_contact","foreign_text","missing","duplicated","stalled","late"])
def test_original_desktop_queue_reconciliation(bridge_app, monkeypatch,tmp_path,ack):
    from fastapi.testclient import TestClient
    from tests.test_application.outbox_fixture import claim, report
    from app.application import wechat_reception as wr
    from app.mod_sdk import host_services as host
    from app.domain.shared_services import user_cs_pipeline as pipes
    monkeypatch.setenv("XCAGI_DATA_DIR",str(tmp_path))
    monkeypatch.setattr(pipes,"_pipeline_roots",lambda:[tmp_path/"pipelines"])
    (tmp_path/"pipelines").mkdir()
    contact="合成队列客-"+str(uuid4())
    (tmp_path/"wechat-allowlist.json").write_text(json.dumps([contact]),"utf8")
    monkeypatch.setattr(host,"_primary_contact_name",lambda _:contact)
    monkeypatch.setattr(host,"get_desktop_automation_service",lambda:wr.DesktopQueueWeChatSender())
    uid=980072
    text="合成交付修订通知-"+str(uuid4())
    route="/api/mod/xcagi-customer-service-bridge/user-cs/delivery/notify-progress"
    req={"market_user_id":uid,"contact_name":contact,"message":text}
    with TestClient(bridge_app) as c:
        first=c.post(route,json=req).json()
        assert first["delivery_state"]=="queued" and not first["success"],first
        item=claim()
        assert item["target"]==contact and item["text"]==first["data"]["message"]
        assert item["market_user_id"]==uid
        assert c.post(route,json=req).json()["delivery_state"]=="queued"
        if ack=="stalled":
            stored=wr._load_active_outbox()
            stored[0]["updated_at"]-=181
            stored[0]["claimed_at"]-=181
            wr._save_active_outbox(stored)
        else:
            received=report(item, ok=ack not in ("unknown","late"))
            assert received["status"]==("uncertain" if ack in ("unknown","late") else "sent")
            assert not received["recipient_confirmed"]
        if ack in ("foreign_uid","foreign_contact","foreign_text","missing","duplicated"):
            stored=wr._load_active_outbox()
            if ack=="foreign_uid":
                stored[0]["market_user_id"]=uid+1
            elif ack=="foreign_contact":
                stored[0]["target"]="另一个合成客户"
            elif ack=="foreign_text":
                stored[0]["text"]="另一个合成消息"
            elif ack=="missing":
                stored=[]
            else:
                stored.append(dict(stored[0]))
            wr._save_active_outbox(stored)
        count=len(wr._load_active_outbox())
        replay=c.post(route,json=req).json()
        assert len(wr._load_active_outbox())==count
        assert replay["delivery_state"]==("sent" if ack=="sent" else "unknown"), replay
        receipt=replay["data"]["send_result"]
        assert not receipt["readback_verified"] and not receipt["recipient_confirmed"]
        saved=pipes.load_pipeline(uid)
        assert bool(saved.get("delivery",{}).get("last_progress_notice_at")) is (ack=="sent")
        assert claim() is None
        if ack=="late":
            assert report(item, ok=True)["status"]=="sent"
            assert c.post(route,json=req).json()["delivery_state"]=="sent"
            assert len(wr._load_active_outbox())==1
            assert pipes.load_pipeline(uid)["delivery"]["last_progress_notice_at"]
