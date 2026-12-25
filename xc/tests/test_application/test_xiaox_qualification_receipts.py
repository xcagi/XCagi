"""Original qualification receipt reconciliation and queued admission boundaries."""

from __future__ import annotations

import json
from dataclasses import replace

import httpx
import pytest

from app.application.agent_runtime import configuration, gateway
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.xiaox_http_runtime import runtime_entry as runtime_entry
from tests.test_application.test_xiaox_account_configuration import account as account
from tests.test_application.test_xiaox_queued_runtime import create


@pytest.fixture
def unresolved_receipt(account):
    key = "a" * 32
    account.pending_request_id = key
    account.succeeds = False
    account.error_code = "runtime_qualification_receipt_pending"
    with pytest.raises(configuration.RuntimeSetupError):
        configuration.get_account_runtime_settings("41", qualify=True)
    settings = account.attempts[0][0]
    account.receipt = {
        "client_request_id": key,
        "state": "completed",
        "rejection": {
            "code": "CODEX_UPSTREAM_QUOTA_EXHAUSTED",
            "provider": "litellm",
            "model": "team-model",
            "response_model": "claude-fixture",
            "key_source": "platform",
            "config_revision": "7",
            "billing_status": "released",
        },
    }
    return settings, settings.qualification_file.with_name("setup-attempt.json")


@pytest.mark.parametrize(
    ("section", "field", "value"),
    [
        (None, "client_request_id", "b" * 32),
        (None, "state", "receipt_missing"),
        (None, "state", "failed"),
        (None, "rejection", None),
        ("rejection", "code", "unknown"),
        ("rejection", "code", []),
        ("rejection", "provider", "other-provider"),
        ("rejection", "model", "other-model"),
        ("rejection", "response_model", "other-response"),
        ("rejection", "config_revision", "8"),
        ("rejection", "key_source", "user_override"),
        ("rejection", "billing_status", "pending"),
    ],
)
def test_unbound_or_incomplete_receipt_keeps_original_pending_request(
    account, unresolved_receipt, section, field, value
):
    _, attempt = unresolved_receipt
    original = attempt.read_bytes()
    (account.receipt[section] if section else account.receipt)[field] = value
    for _ in range(2):
        status = configuration.get_account_runtime_status("41")
        assert status["qualification"] == "in_progress" and status["retry_required"] is False
        with pytest.raises(configuration.RuntimeSetupError) as retry:
            configuration.get_account_runtime_settings("41", qualify=True, retry=True)
        assert retry.value.code == "runtime_qualification_receipt_pending"
        assert attempt.read_bytes() == original
    assert len(account.attempts) == 1


def test_receipt_query_cannot_release_another_accounts_attempt(account, unresolved_receipt):
    settings, attempt = unresolved_receipt
    original = attempt.read_bytes()
    calls = len(account.calls)
    assert configuration.get_account_runtime_status("42")["qualification"] == "required"
    assert len(account.calls) == calls + 1  # Other account only resolves its own route.
    previous = json.loads(original)
    assert (
        configuration._check_qualification_receipt(
            replace(settings.route, credential="private-account-42"), previous
        )
        == previous
    )
    assert account.calls[-1].headers["Authorization"] == "Bearer private-account-42"
    assert account.calls[-1].url.path.endswith("/" + account.pending_request_id)
    assert attempt.read_bytes() == original and len(account.attempts) == 1


def test_confirmed_context_limit_preserves_independent_qualification(account, unresolved_receipt):
    _, attempt = unresolved_receipt
    account.receipt["rejection"]["code"] = "CODEX_UPSTREAM_CONTEXT_LIMIT"
    status = configuration.get_account_runtime_status("41")
    assert status["qualification"] == "failed" and status["retry_required"] is True
    assert status["error_code"] == "runtime_qualification_receipt_unavailable"
    assert json.loads(attempt.read_text())["pending_request_id"] is None
    assert len(account.attempts) == 1


@pytest.mark.parametrize(
    "defect", [None, "client_request_id", "provider", "billing_status", "usage", "terminal_status"]
)
def test_generated_terminal_requires_original_settled_proof(account, unresolved_receipt, defect):
    _, attempt = unresolved_receipt
    original = attempt.read_bytes()
    account.receipt.pop("rejection")
    usage = {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}
    proof = {
        "schema": "xcmax.responses-billing.v1",
        "provider": "litellm",
        "model": "team-model",
        "key_source": "platform",
        "config_revision": "7",
        "client_request_id": account.pending_request_id,
        "usage": usage,
        "billing_status": "settled",
        "billed": True,
        "request_id": "original-wallet-request",
        "hold_no": "original-wallet-hold",
        "charge_amount": "0.01",
    }
    if defect and defect != "terminal_status":
        proof[defect] = "mismatched"
    account.receipt["response"] = {
        "id": "original-response",
        "status": [] if defect == "terminal_status" else "completed",
        "model": "claude-fixture",
        "usage": usage,
        "xcagi": proof,
    }
    status = configuration.get_account_runtime_status("41")
    if defect:
        assert status["qualification"] == "in_progress" and status["retry_required"] is False
        assert attempt.read_bytes() == original
    else:
        assert status["error_code"] == "runtime_qualification_receipt_unavailable"
        assert status["qualification"] == "failed" and status["retry_required"] is True
        assert json.loads(attempt.read_text())["pending_request_id"] is None
    assert len(account.attempts) == 1  # A terminal receipt never substitutes for qualification.


@pytest.mark.parametrize(
    ("http_status", "reason"),
    [(401, "access_denied"), (403, "access_denied"), (404, "not_found"), (502, "read_unavailable")],
)
def test_receipt_read_failure_exposes_only_safe_diagnostic(
    account, unresolved_receipt, monkeypatch, http_status, reason
):
    from app.application.agent_runtime.runtime_error_surface import public_runtime_failure

    settings, attempt = unresolved_receipt
    previous = json.loads(attempt.read_text())
    original = attempt.read_bytes()

    def respond(request):
        assert request.method == "GET"
        return httpx.Response(http_status, json={"detail": "PRIVATE provider detail"})

    monkeypatch.setattr(
        configuration,
        "httpx_sync_client",
        lambda **kwargs: httpx.Client(transport=httpx.MockTransport(respond), **kwargs),
    )
    from app.application.agent_runtime import receipt_reconciliation

    monkeypatch.setattr(
        receipt_reconciliation,
        "httpx_sync_client",
        lambda **kwargs: httpx.Client(transport=httpx.MockTransport(respond), **kwargs),
    )
    diagnostic = {}
    assert (
        configuration._check_qualification_receipt(settings.route, previous, diagnostic=diagnostic)
        == previous
    )
    assert diagnostic == {"reason": reason}
    failure = configuration._qualification_failure(previous, receipt_problem=reason)
    assert failure.receipt_problem == reason
    projected = public_runtime_failure(failure)
    assert projected["receipt_problem"] == reason
    assert "PRIVATE" not in str(projected)
    assert attempt.read_bytes() == original and len(account.attempts) == 1


def test_first_queued_setup_receipt_unknown_is_not_business_execution(runtime_entry, monkeypatch):
    from app.application.agent_runtime.chat import runtime_chat_payload
    from app.application.agent_runtime.configuration import RuntimeSetupError

    state = runtime_entry
    run_id = create(state)
    assert state.repository.get(run_id).metadata["xiaox_runtime"]["generation"] == 0

    def blocked():
        raise RuntimeSetupError(
            "runtime_qualification_receipt_unknown",
            "原模型验收回执尚待核对",
            receipt_problem="settling",
        )

    monkeypatch.setattr(gateway, "runtime_settings", blocked)
    state.drain(run_id)
    run = state.repository.get(run_id)
    result = run.final_output["xiaox_result"]
    assert run.status == "blocked"
    assert result["error_code"] == "runtime_qualification_receipt_unknown"
    assert result["execution_started"] is False
    assert state.calls == state.servers == []
    payload = runtime_chat_payload(result)
    assert payload["execution_started"] is False
    assert payload["requires_reconciliation"] is False
    assert "本轮未开始" in payload["data"]["thinking_steps"]
    assert "仍在结算" in payload["data"]["thinking_steps"]


def test_explicit_retry_reconciles_and_requalifies_in_one_call(account, unresolved_receipt):
    _, attempt = unresolved_receipt
    account.receipt["rejection"]["code"] = "CODEX_UPSTREAM_CONTEXT_LIMIT"
    account.succeeds = True
    account.pending_request_id = None

    qualified = configuration.get_account_runtime_settings("41", qualify=True, retry=True)

    assert qualified.require_qualified() == qualified.route
    assert len(account.attempts) == 2
    assert json.loads(attempt.read_text())["pending_request_id"] is None
    assert json.loads(attempt.read_text())["state"] == "passed"
    configuration.get_account_runtime_settings("41", qualify=True, retry=True)
    assert len(account.attempts) == 2


def test_explicit_retry_does_not_reprobe_reconciled_quota_exhaustion(account, unresolved_receipt):
    _, attempt = unresolved_receipt
    account.succeeds = True
    with pytest.raises(configuration.RuntimeSetupError) as error:
        configuration.get_account_runtime_settings("41", qualify=True, retry=True)
    assert error.value.code == "runtime_model_quota_exhausted"
    assert len(account.attempts) == 1
    assert json.loads(attempt.read_text())["pending_request_id"] is None


def _expire_receipt_deadline(attempt):
    record = json.loads(attempt.read_text())
    record["pending_receipt_until"] = 1.0
    attempt.write_text(json.dumps(record))


def test_expired_terminal_receipt_releases_the_settlement_without_manual_retry(
    account, unresolved_receipt
):
    _, attempt = unresolved_receipt
    _expire_receipt_deadline(attempt)
    account.receipt = {"client_request_id": "a" * 32, "state": "failed", "retry_safe": True}
    account.succeeds = True
    account.pending_request_id = None

    settings = configuration.get_account_runtime_settings("41", qualify=True)

    assert settings.require_qualified() == settings.route
    record = json.loads(attempt.read_text())
    assert record["pending_request_id"] is None
    assert record["state"] == "passed"
    assert len(account.attempts) == 2


def test_missing_original_with_legacy_retry_hint_never_starts_another_qualification(
    account, unresolved_receipt
):
    _, attempt = unresolved_receipt
    _expire_receipt_deadline(attempt)
    account.receipt = {"client_request_id": "a" * 32, "state": "not_found", "retry_safe": True}
    account.succeeds = True
    account.pending_request_id = None
    with pytest.raises(configuration.RuntimeSetupError):
        configuration.get_account_runtime_settings("41", qualify=True)
    assert json.loads(attempt.read_text())["pending_request_id"] == "a" * 32
    assert len(account.attempts) == 1


def test_confirmed_failed_receipt_does_not_repeat_automatic_requalification(
    account, unresolved_receipt
):
    _, attempt = unresolved_receipt
    _expire_receipt_deadline(attempt)
    record = json.loads(attempt.read_text())
    record["automatic_receipt_retry_used"] = True
    attempt.write_text(json.dumps(record))
    account.receipt = {"client_request_id": "a" * 32, "state": "failed", "retry_safe": True}
    account.succeeds = True
    with pytest.raises(configuration.RuntimeSetupError) as error:
        configuration.get_account_runtime_settings("41", qualify=True)
    assert error.value.code == "runtime_qualification_receipt_unavailable"
    assert len(account.attempts) == 1
    archived = json.loads(attempt.with_name("attempt-reconciled-" + "a" * 32 + ".json").read_text())
    assert archived["reconciled_request_id"] == "a" * 32


def test_unexpired_terminal_receipt_keeps_waiting_for_its_deadline(account, unresolved_receipt):
    _, attempt = unresolved_receipt
    account.receipt = {"client_request_id": "a" * 32, "state": "failed"}
    with pytest.raises(configuration.RuntimeSetupError) as error:
        configuration.get_account_runtime_settings("41", qualify=True)
    assert error.value.code == "runtime_qualification_receipt_pending"
    assert len(account.attempts) == 1
    assert json.loads(attempt.read_text())["pending_request_id"] == "a" * 32


@pytest.mark.parametrize(
    "state", [None, "unknown", "failed", "not_found", "receipt_missing", "settling"]
)
def test_expired_unproven_receipt_never_starts_another_paid_qualification(
    account, unresolved_receipt, state
):
    _, attempt = unresolved_receipt
    _expire_receipt_deadline(attempt)
    account.receipt = {"client_request_id": "a" * 32, "state": state}
    account.succeeds = True
    account.pending_request_id = None
    with pytest.raises(configuration.RuntimeSetupError):
        configuration.get_account_runtime_settings("41", qualify=True)
    assert json.loads(attempt.read_text())["pending_request_id"] == "a" * 32
    assert len(account.attempts) == 1


def test_expired_http_404_never_releases_the_original_request(
    account, unresolved_receipt, monkeypatch
):
    from app.application.agent_runtime import receipt_reconciliation

    settings, attempt = unresolved_receipt
    _expire_receipt_deadline(attempt)
    previous = json.loads(attempt.read_text())
    monkeypatch.setattr(
        receipt_reconciliation,
        "httpx_sync_client",
        lambda **kwargs: httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(404)), **kwargs
        ),
    )
    result = configuration._check_qualification_receipt(settings.route, previous)
    assert result["pending_request_id"] == "a" * 32
    assert not result.get("receipt_timeout_released")


@pytest.mark.parametrize("max_age", ["0", "86400"])
@pytest.mark.parametrize("failure", ["pending", "unknown", "quota"])
def test_status_never_reuses_old_pass_over_current_failed_attempt(
    account, monkeypatch, max_age, failure
):
    settings = configuration.get_account_runtime_settings("41", qualify=True)
    attempt = settings.qualification_file.with_name("setup-attempt.json")
    record = json.loads(attempt.read_text())
    code = {
        "pending": "runtime_qualification_receipt_pending",
        "unknown": "runtime_qualification_receipt_unknown",
        "quota": "runtime_model_quota_exhausted",
    }[failure]
    record.update(
        state="failed",
        error_code=code,
        qualified_at=None,
        pending_request_id=None if failure == "quota" else "a" * 32,
        pending_receipt_until=0 if failure == "unknown" else 10_000_000_000,
    )
    attempt.write_text(json.dumps(record))
    account.receipt = {"client_request_id": "a" * 32, "state": "settling"}
    monkeypatch.setenv("XCAGI_RUNTIME_QUALIFICATION_MAX_AGE_SEC", max_age)
    original = attempt.read_bytes()
    status = configuration.get_account_runtime_status("41")
    assert (
        status["qualification"]
        == {"pending": "in_progress", "unknown": "blocked", "quota": "failed"}[failure]
    )
    assert status["error_code"] == code
    with pytest.raises(configuration.RuntimeSetupError):
        configuration.get_account_runtime_settings("41", qualify=True)
    assert attempt.read_bytes() == original
    assert len(account.attempts) == 1


@pytest.mark.parametrize(
    "state", ["failed", "not_found", "receipt_missing", "settling", "unknown", None, []]
)
def test_expired_unverified_receipt_retains_original_key_even_on_retry(
    account, unresolved_receipt, state
):
    _, attempt = unresolved_receipt
    _expire_receipt_deadline(attempt)
    account.receipt = {"client_request_id": "a" * 32, "state": state}
    account.succeeds = True
    for retry in (False, True):
        with pytest.raises(configuration.RuntimeSetupError) as error:
            configuration.get_account_runtime_settings("41", qualify=True, retry=retry)
        assert error.value.code == "runtime_qualification_receipt_unknown"
    assert json.loads(attempt.read_text())["pending_request_id"] == "a" * 32
    assert len(account.attempts) == 1


def test_expired_verified_terminal_automatically_qualifies_once_and_archives_original(
    account, unresolved_receipt
):
    _, attempt = unresolved_receipt
    _expire_receipt_deadline(attempt)
    account.receipt["rejection"]["code"] = "CODEX_UPSTREAM_CONTEXT_LIMIT"
    account.succeeds = True
    account.pending_request_id = None
    settings = configuration.get_account_runtime_settings("41", qualify=True)
    assert settings.require_qualified() == settings.route
    assert len(account.attempts) == 2
    assert json.loads(attempt.read_text())["state"] == "passed"
    archived = json.loads(attempt.with_name("attempt-reconciled-" + "a" * 32 + ".json").read_text())
    assert archived["reconciled_request_id"] == "a" * 32


def test_automatic_requalification_is_not_repeated_after_a_second_failure(
    account, unresolved_receipt
):
    _, attempt = unresolved_receipt
    _expire_receipt_deadline(attempt)
    record = json.loads(attempt.read_text())
    record["automatic_receipt_retry_used"] = True
    attempt.write_text(json.dumps(record))
    account.receipt["rejection"]["code"] = "CODEX_UPSTREAM_CONTEXT_LIMIT"
    account.succeeds = True
    with pytest.raises(configuration.RuntimeSetupError) as error:
        configuration.get_account_runtime_settings("41", qualify=True)
    assert error.value.code == "runtime_qualification_receipt_unavailable"
    assert len(account.attempts) == 1


def test_expired_verified_quota_rejection_does_not_automatically_retry(account, unresolved_receipt):
    _, attempt = unresolved_receipt
    _expire_receipt_deadline(attempt)
    account.succeeds = True
    with pytest.raises(configuration.RuntimeSetupError) as error:
        configuration.get_account_runtime_settings("41", qualify=True)
    assert error.value.code == "runtime_model_quota_exhausted"
    assert len(account.attempts) == 1
