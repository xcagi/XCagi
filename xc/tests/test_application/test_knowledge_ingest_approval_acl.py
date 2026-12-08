"""Exercise object-scoped knowledge ingestion through the original approval and receipt."""

from app.application import dataset_rag_app_service as dataset
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.dataset_rag import dataset_client as dataset_client
from tests.fixtures.dataset_rag import dataset_http_actor as dataset_http_actor
from tests.fixtures.dataset_rag import make_dataset_service as make_dataset_service


def test_approved_ingest_still_respects_original_document_owner(
    tmp_path,
    monkeypatch,
    dataset_http_actor,
    dataset_client,
    trusted_actor,
    make_dataset_service,
    local_tools,
):
    service = make_dataset_service(rebuild_workers_enabled=False)
    monkeypatch.setattr(dataset, "_dataset_rag_app_service", service)
    owner = dataset_http_actor
    other = trusted_actor(tenant_id=7, role="dataset-writer")
    owner_client = dataset_client(owner)
    other_client = dataset_client(other)
    endpoint = "/api/knowledge/v1/datasets/scope-policy/documents"
    original = {
        "source": "team-policy.txt", "document_id": "policy", "tenant_id": "7",
        "text": "The approved revision belongs to the policy owner.",
        "metadata": {"acl": {"allow_actors": [str(owner.user_id)]}},
    }
    response = owner_client.post(endpoint, json=original)
    assert response.status_code == 200 and response.json()["success"], response.text
    snapshot = tmp_path / "dataset_store.json"
    before = snapshot.read_bytes()
    change = {**original, "metadata": {}, "text": "An updated revision of the policy."}
    denied = other_client.post(endpoint, json=change)
    receipt = denied.json()
    assert receipt.get("success") is False, denied.text
    run = other_client.repository.get(receipt["run_id"])
    assert run.user_id == str(other.user_id) and run.tool_calls
    assert snapshot.read_bytes() == before
    reopened = make_dataset_service(rebuild_workers_enabled=False)
    monkeypatch.setattr(dataset, "_dataset_rag_app_service", reopened)
    accepted = owner_client.post(endpoint, json={**change, "metadata": original["metadata"]})
    assert accepted.status_code == 200 and accepted.json()["success"], accepted.text
    assert snapshot.read_bytes() != before
