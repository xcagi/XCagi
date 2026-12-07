"""Wire vectors from @fddnpm/fasc-openapi-node-sdk 5.4.7, utils.sign()."""

import json
from urllib.parse import urlencode

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.shared_services.user_cs_pipeline import load_pipeline, save_pipeline
from app.fastapi_routes.contract_lifecycle_api import router

URL = "/api/contract-lifecycle/esign/webhook"
SECRET = "synthetic-offline-fasc-secret"
HEADERS = {
    "X-FASC-App-Id": "xcagi-test-app",
    "X-FASC-Sign-Type": "HMAC-SHA256",
    "X-FASC-Timestamp": "1760000000123",
    "X-FASC-Nonce": "a1b2c3d4e5f60718293a4b5c6d7e8f90",
    "X-FASC-Event": "sign-task-finished",
    "X-FASC-Sign": "993a688efbe29c280e1686c58f2cfaa51a3ceb6d008acf1defce547f87ea4a8b",
}
BIZ = {
    "signTaskId": "provider-test-23",
    "signTaskStatus": "task_finished",
    "transReferenceId": "731",
    "userName": "合成 & = + 身份",
}


def encoded(biz):
    return json.dumps(biz, ensure_ascii=False, separators=(",", ":"))


def register(customer=731, **changes):
    task = {
        "provider": "fadada",
        "provider_app_id": HEADERS["X-FASC-App-Id"],
        "trans_reference_id": str(customer),
        "task_id": BIZ["signTaskId"],
        "market_user_id": customer,
        "status": "pending",
        **changes,
    }
    save_pipeline(
        {
            "market_user_id": customer,
            "contract_lifecycle": {"status": "pending", "esign_task": task},
            "original_contract": {"revision": 9},
        }
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("ESIGN_PROVIDER", "fadada")
    monkeypatch.setenv("FADADA_APP_ID", HEADERS["X-FASC-App-Id"])
    monkeypatch.setenv("FADADA_APP_SECRET", SECRET)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        yield client


def post(client, *, biz=None, headers=HEADERS):
    return client.post(
        URL, headers=headers, data={"bizContent": encoded(BIZ) if biz is None else biz}
    )


@pytest.mark.parametrize(
    ("state", "signature"),
    [
        ("task_finished", HEADERS["X-FASC-Sign"]),
        ("sign_completed", "300d34e3a1cac6de0300b55cb4245f39be5b5112483d2e67486addacc9ba121e"),
    ],
)
def test_publisher_signature_commits_only_registered_contract_and_retries(
    client, tmp_path, state, signature
):
    register()
    register(732, task_id="other-original")
    other = load_pipeline(732)
    headers = {**HEADERS, "X-FASC-Sign": signature}
    biz = encoded({**BIZ, "signTaskStatus": state})
    assert post(client, headers=headers, biz=biz).json() == {"msg": "success"}
    doc = load_pipeline(731)
    assert (
        doc["contract_lifecycle"]["status"]
        == doc["contract_lifecycle"]["esign_task"]["status"]
        == "signed"
    )
    assert doc["original_contract"] == {"revision": 9}
    path = tmp_path / "data/user_cs_pipelines/731.json"
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    assert post(client, headers=headers, biz=biz).json() == {"msg": "success"}
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert load_pipeline(732) == other


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("X-FASC-App-Id", "other-app"),
        ("X-FASC-Sign-Type", "OTHER"),
        ("X-FASC-Event", "sign-task-signed"),
        ("X-FASC-Timestamp", "1760000000124"),
        ("X-FASC-Nonce", ""),
        ("X-FASC-Sign", "0" * 64),
    ],
)
def test_bad_signature_never_creates_a_contract(client, tmp_path, field, value):
    response = post(client, headers={**HEADERS, field: value})
    assert response.status_code == 403
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize(
    ("biz", "event", "signature"),
    [
        (
            encoded(BIZ),
            "sign-task-signed",
            "9c6313bbf1baa9c491a2615293749b341aa4d695ef57c4b51aa7b7ac47256e19",
        ),
        (
            encoded({**BIZ, "signTaskStatus": "sign_progress"}),
            "sign-task-finished",
            "f10ad25c6ebb3036be197c3db97b3ebef93be055cce2c2b208ac290c5816334a",
        ),
        (
            encoded({**BIZ, "transReferenceId": "732"}),
            "sign-task-finished",
            "681178378bb9bdde3c987d672d8e4a40867d03ed96cc4b65391265dd204d4680",
        ),
        (
            encoded({k: v for k, v in BIZ.items() if k != "transReferenceId"}),
            "sign-task-finished",
            "0f5d4e7e2fb82ee7bccfad47e46235334e157a66eaf4b91725791cb8e06a313d",
        ),
        (
            '{"signTaskId":"bad","signTaskId":"provider-test-23"}',
            "sign-task-finished",
            "2e4edf73e1082d6e79beac7f9e9fbaa6e2d8e22259d200bc2c9370818f0c4205",
        ),
        (
            "[]",
            "sign-task-finished",
            "6ed188008ac319caa11a6f2c22ae10c9a574e9a991893cdd653bdb2de565df32",
        ),
    ],
)
def test_signed_noncompletion_or_unmatched_reference_preserves_original(
    client, tmp_path, biz, event, signature
):
    register()
    before = load_pipeline(731)
    headers = {**HEADERS, "X-FASC-Event": event, "X-FASC-Sign": signature}
    assert post(client, headers=headers, biz=biz).status_code == 400
    assert load_pipeline(731) == before
    assert not list(tmp_path.rglob("732.json"))


@pytest.mark.parametrize(
    "changes",
    [
        {"provider_app_id": "other-app"},
        {"provider_app_id": None},
        {"trans_reference_id": "732"},
        {"task_id": "replaced"},
        {"status": "cancelled"},
    ],
)
def test_verified_message_requires_exact_local_registration(client, changes):
    register(**changes)
    before = load_pipeline(731)
    assert post(client).status_code == 400
    assert load_pipeline(731) == before


def test_ambiguous_wire_data_tampering_and_unconfigured_channel(client, tmp_path, monkeypatch):
    assert post(client, biz=encoded(BIZ) + " ").status_code == 403
    headers = list(HEADERS.items()) + [("X-FASC-App-Id", HEADERS["X-FASC-App-Id"])]
    assert post(client, headers=headers).status_code == 400
    duplicate = urlencode([("bizContent", encoded(BIZ)), ("bizContent", encoded(BIZ))])
    response = client.post(
        URL,
        content=duplicate,
        headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 400
    monkeypatch.delenv("FADADA_APP_SECRET")
    assert post(client).status_code == 503
    assert not list(tmp_path.rglob("*.json"))


@pytest.mark.parametrize(("task_status", "http_status"), [("signed", 200), ("pending", 400)])
def test_delayed_callback_preserves_later_lifecycle(client, task_status, http_status):
    register(status=task_status)
    doc = load_pipeline(731)
    doc["contract_lifecycle"]["status"] = "effective"
    doc = save_pipeline(doc)
    assert post(client).status_code == http_status
    assert load_pipeline(731) == doc
