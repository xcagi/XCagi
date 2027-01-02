"""Offline receipt integrity across the original customer route, queue and desktop boundary."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.application import wechat_reception as queue
from tests.test_application.outbox_fixture import HOST, ack, claim, prepare
from tests.test_application.test_customer_ack_settlement import CONTACT, desk as desk
from tests.test_mod_sdk.test_customer_service_bridge_routes import bridge_app as bridge_app

ROUTE = "delivery/notify-software"


@pytest.mark.parametrize(
    "field",
    [
        "status",
        "claim_id",
        "order_id",
        "id",
        "binding",
        "dispatch_id",
        "message_sent",
        "ok",
        "after.peer",
        "after.window",
        "after.target",
        "after.rows",
        "results",
        "row",
        "direction",
        "sha256",
        "kind",
        "clicked",
        "recipient_received",
        "recipient_confirmed",
        "execution",
        "timeout",
    ],
)
def test_mismatched_receipt_never_promotes_or_reissues(desk, field):
    desk(ROUTE)
    body = claim()["report"]
    if field.startswith("after."):
        del body["after"][field.split(".")[1]]
    elif field in ("row", "direction", "sha256", "kind"):
        body["results"][0][field] = "inbound"
    elif field in body:
        del body[field]
    else:
        body[field] = True
    assert not ack(body).get("message_sent")
    for _ in range(2):
        assert not desk(ROUTE)["success"]
        assert not queue.claim_wechat_active(HOST)
    assert len(queue._load_active_outbox()) == 1


def test_claim_and_prepare_are_single_use(desk):
    desk(ROUTE)
    assert queue.claim_wechat_active() is None
    with ThreadPoolExecutor(4) as pool:
        jobs = list(filter(None, pool.map(queue.claim_wechat_active, [HOST] * 4)))
    assert len(jobs) == 1
    item = jobs[0]
    scope = {k: item[k] for k in ("id", "claim_id", "binding", "order_id")}
    body = dict(
        scope,
        status="prepare",
        parts=queue._parts(item),
        before=dict(target=CONTACT, rows=[], peer="1" * 64, window="2" * 64),
    )
    assert not queue.ack_wechat_active("other", body)["ok"]
    assert not ack(dict(body, parts=[{"kind": "text", "sha256": "f" * 64}]))["ok"]
    evidence = prepare(item)
    assert not ack(body)["ok"]
    assert not queue.ack_wechat_active("other", evidence)["ok"]
    for bad in ({"ok": True}, {"ok": True, "message_sent": True}, {"status": "sent", "ok": True}):
        result = ack(dict(scope, dispatch_id=evidence["dispatch_id"], **bad))
        assert result["status"] == "uncertain" and not result["message_sent"]
    assert not desk(ROUTE)["success"]
    assert ack(evidence)["message_sent"] and desk(ROUTE)["success"]
    assert not ack(evidence)["ok"] and len(queue._load_active_outbox()) == 1


@pytest.mark.parametrize(
    "names",
    [
        [],
        [CONTACT, CONTACT],
        [CONTACT + "…"],
        [CONTACT + "乙"],
        [CONTACT, CONTACT + " "],
        [CONTACT, "另一个"],
    ],
)
def test_authorization_change_after_claim_stops_preparation(desk, names):
    desk(ROUTE)
    item = queue.claim_wechat_active(HOST)
    (queue._wechat_data_dir() / "wechat-allowlist.json").write_text(json.dumps(names))
    proof = {k: item[k] for k in ("id", "claim_id", "binding", "order_id")}
    assert not ack(
        dict(
            proof,
            status="prepare",
            parts=queue._parts(item),
            before=dict(target=CONTACT, rows=[], peer="a" * 64, window="c" * 64),
        )
    )["ok"]
    assert not queue.claim_wechat_active(HOST)


@pytest.mark.parametrize("rows", [["c"], ["c", "c"], ["d", "0"], ["c", "a", "0"]])
def test_old_preview_replaced_or_extra_row(desk, rows):
    desk(ROUTE)
    body = claim()["report"]
    body["after"]["rows"] = [x * 64 for x in rows]
    assert ack(body)["status"] == "uncertain"
    assert desk(ROUTE)["delivery_state"] == "unknown"


def test_late_channel_result_is_attached_before_business_reentry(desk):
    from app.domain.shared_services.user_cs_pipeline import _pipeline_file
    from tests.test_application.test_customer_ack_settlement import UID

    desk(ROUTE)
    item = claim()
    path = _pipeline_file(UID)
    ledger = path.parent / "notice_receipts" / path.name

    def original():
        return json.loads(ledger.read_text())["outbound_receipts"][item["order_id"]]

    assert original()["id"] == item["id"] and original()["delivery_state"] == "queued"
    assert not ack(dict(item["report"], ok=False))["message_sent"]
    assert original()["channel_state"] == "unknown"
    assert ack(item["report"])["message_sent"]
    assert original()["channel_state"] == "sent" and not original().get("recipient_confirmed")
    assert desk(ROUTE)["success"] and original()["delivery_state"] == "sent"


def test_prior_row_cannot_settle_another_order(desk):
    desk(ROUTE)
    assert ack(claim()["report"])["message_sent"]
    assert desk(ROUTE)["success"]
    next_route = "wechat/send-connected-welcome"
    desk(next_route)
    assert not ack(claim()["report"])["message_sent"]
    assert not desk(next_route)["success"]
    assert len(queue._load_active_outbox()) == 2


def test_authorized_contact_changed_during_claim(desk):
    from app.domain.shared_services import user_cs_pipeline as pipeline
    from tests.test_application.test_customer_ack_settlement import UID

    desk(ROUTE)
    item = queue.claim_wechat_active(HOST)
    original = pipeline.load_pipeline(UID)
    original["intake_form"]["name"] = "变更后的合成联系人"
    pipeline.save_pipeline(original)
    scope = {k: item[k] for k in ("id", "claim_id", "binding", "order_id")}
    before = dict(target=CONTACT, rows=[], peer="1" * 64, window="2" * 64)
    assert not ack(dict(scope, status="prepare", parts=queue._parts(item), before=before))["ok"]
    assert not queue.claim_wechat_active(HOST)


def test_workflow_retry_is_bound_to_the_original_dispatch(monkeypatch, tmp_path):
    from app.application.tools.workflow_tools.dispatch import execute_registered_workflow_tool

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("app.utils.deployment.is_desktop_mode", lambda: True)
    monkeypatch.setattr("app.infrastructure.aiopen.principal_context.current_screen_principal", lambda: None)
    other = "合成乙"
    (tmp_path / "wechat-allowlist.json").write_text(json.dumps([CONTACT, other]))
    file = tmp_path / "synthetic.jpg"
    file.write_bytes(b"offline fixture")
    context = {"user_id": "1", "tenant_id": "2", "tool_call_id": "original-call"}

    def submit(**changes):
        params = dict(target=CONTACT, text="合成消息", files=[str(file)], _runtime_context=context)
        return execute_registered_workflow_tool("wechat", "send", {**params, **changes})

    first = submit()
    assert first["queued"] and not first["message_sent"]
    assert submit()["id"] == first["id"]
    for change in (dict(target=other), dict(text="新内容"), dict(files=[])):
        assert submit(**change)["code"] == "WECHAT_SEND_REJECTED"
    assert queue.claim_wechat_active(HOST, ["1", "3"]) is None
    item = queue.claim_wechat_active(HOST, ["1", "2"])
    assert item["id"] == first["id"]
    report = prepare(item)
    assert not ack(dict(report, ok=False))["message_sent"]
    unknown = submit()
    assert unknown["id"] == item["id"] and unknown["reconciliation_required"] and not unknown["queued"]
    assert ack(report)["message_sent"]
    final = submit()
    assert final["id"] == first["id"] and final["replayed"] and final["message_sent"]
    assert final["delivery_evidence"]["recipient_confirmed"] == "unverified"
    file.write_bytes(b"replaced attachment data")
    assert submit()["code"] == "WECHAT_SEND_REJECTED"
    assert len(queue._load_active_outbox()) == 1
