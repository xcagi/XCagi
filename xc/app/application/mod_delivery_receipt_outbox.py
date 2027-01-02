"""Durable caller-scoped delivery receipts, retried after login and page refresh."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import re
from bisect import bisect_right
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import HTTPException, Request
from xcagi_core import write_private

from app.application.private_mod_delivery_artifacts import DeliveryRemoteError
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.time import utc_now_iso_z

_DELIVERY_ERRORS: tuple[type[Exception], ...] = RECOVERABLE_ERRORS + (
    HTTPException,
    DeliveryRemoteError,
)


_INTERACTIVE_RETRY_SECONDS = 3.0
logger = logging.getLogger(__name__)
_EMPLOYEE_RECEIPT_ENDPOINT = "/api/customer-service/employee-install-receipts"
_EMPLOYEE_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,95}\Z")



def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _directory(owner: str) -> Path:
    from app.utils.path_io.path_utils import get_app_data_dir

    if not owner:
        raise ValueError("Delivery receipt requires an authenticated workspace owner")
    path = Path(get_app_data_dir()) / "mod-delivery-receipts" / _digest(owner)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def _save(path: Path, row: dict[str, Any]) -> None:
    write_private(path, json.dumps(row, ensure_ascii=False, sort_keys=True))


def record_installed_delivery(
    *,
    owner: str,
    ticket_id: int,
    artifact_kind: str,
    artifact_id: str,
    version: str,
    package_sha256: str,
    receipt_token: str,
    employee_market_id: int | None = None,
) -> str:
    """Persist the signed grant before mutation; sending requires installed proof."""
    from app.application.desktop_delivery_receipt import desktop_installation_id
    from app.build_identity import build_identity

    client = desktop_installation_id()
    identity = _digest([owner, ticket_id, artifact_kind, artifact_id, package_sha256, client])
    from app.infrastructure.mods.state_lock import state_lock

    directory = _directory(owner)
    with state_lock(directory):
        return _record_delivery_grant(
            directory=directory,
            identity=identity,
            owner=owner,
            ticket_id=ticket_id,
            artifact_kind=artifact_kind,
            artifact_id=artifact_id,
            version=version,
            package_sha256=package_sha256,
            receipt_token=receipt_token,
            client=client,
            host_sha=build_identity()["git_sha"], employee_market_id=employee_market_id,
        )


async def wait_to_record_installed_delivery(**grant: Any) -> str:
    """Let an ongoing receipt refresh finish before persisting the installation grant."""
    try:
        async with asyncio.timeout(60):
            while True:
                try:
                    return await asyncio.to_thread(record_installed_delivery, **grant)
                except BlockingIOError:
                    await asyncio.sleep(0.05)
    except TimeoutError as exc:
        raise HTTPException(503, "Delivery receipts are busy", headers={"Retry-After": "1"}) from exc


def _record_delivery_grant(
    *,
    directory: Path,
    identity: str,
    owner: str,
    ticket_id: int,
    artifact_kind: str,
    artifact_id: str,
    version: str,
    package_sha256: str,
    receipt_token: str,
    client: str,
    host_sha: str, employee_market_id: int | None = None,
) -> str:
    path = directory / (identity + ".json")
    if path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if (
            previous.get("owner") != owner
            or previous.get("ticket_id") != ticket_id
            or not isinstance(previous.get("payload"), dict)
        ):
            raise ValueError("Delivery receipt identity mismatch")
        if previous["payload"].get("receipt_token") == receipt_token:
            return identity
        # Explicit re-downloads can replace an expired grant even before the old
        # receipt is confirmed. Never change an existing receipt's signed content;
        # retain it for reconciliation and give the new grant its own stable ID.
        identity = _digest([identity, receipt_token])
        path = directory / (identity + ".json")
        if path.exists():
            return identity
    payload = {
        "artifact_kind": artifact_kind,
        "artifact_id": artifact_id,
        "installed_version": version,
        "package_sha256": package_sha256,
        "host": "XCAGI Desktop",
        "host_sha": host_sha,
        "client_instance_id": client,
        "receipt_token": receipt_token,
        "stage": "installed",
        "receipt_id": identity + ":installed",
    }
    _save(
        path,
        {
            "owner": owner,
            **({"employee_market_id": employee_market_id} if employee_market_id else {}),
            "ticket_id": ticket_id,
            "payload": payload,
            "installed_reported": False,
            "runtime_reported": False,
        },
    )
    return identity


async def _runtime_payload(request: Request, row: dict[str, Any]) -> dict[str, Any] | None:
    from app.infrastructure.auth.dependencies import session_id_from_request
    from app.infrastructure.mods.install_receipts import read_verified_install
    from app.infrastructure.mods.mod_manager import (
        ensure_mod_api_ready,
        get_mod_manager,
    )

    installed = row["payload"]
    if installed["artifact_kind"] != "module":
        return None
    mid = installed["artifact_id"]
    current = read_verified_install(mid)
    if (
        not current
        or current.get("requires_restart")
        or current.get("owner_scope") != row["owner"]
        or current.get("package_sha256") != installed["package_sha256"]
        or current.get("package_version") != installed["installed_version"]
    ):
        return None
    if not ensure_mod_api_ready(mid, session_id=session_id_from_request(request)):
        return None
    current = read_verified_install(mid)
    if not current or current.get("runtime_status") != "running":
        return None
    from app.build_identity import build_identity

    if row.get("employee_market_id"):
        key = installed["receipt_id"].removesuffix(":installed")
        if observe_employee(request, mid, digest=installed["package_sha256"]) != key:
            return None
        observe_employee(request, mid, "activated", key, installed["package_sha256"])
    host_sha = build_identity()["git_sha"]
    saved = row.get("runtime_payload")
    if (
        saved
        and saved.get("host_sha") == host_sha
        and saved.get("runtime_files_sha256") == _digest(current["file_sha256"])
    ):
        return dict(saved)
    manifest = json.loads((Path(current["installed_root"]) / "manifest.json").read_text())
    probe = manifest.get("delivery_verification") or {}
    case_id = str(probe.get("case_id") or "").strip()
    if not case_id or probe.get("handler") != "verify_delivery":
        return None
    module = get_mod_manager()._backend_entry_modules.get(mid)
    verify = getattr(module, "verify_delivery", None)
    if not callable(verify):
        return None
    result = verify(request)
    if inspect.isawaitable(result):
        result = await result
    if (
        not isinstance(result, dict)
        or not isinstance(result.get("passed"), bool)
        or not isinstance(result.get("observations"), dict)
        or not result["observations"]
    ):
        return None
    evidence = {
        "case_id": case_id,
        "passed": result["passed"],
        "observations": result["observations"],
        "observed_at": utc_now_iso_z(),
    }
    evidence["evidence_sha256"] = _digest(evidence)
    return dict(
        installed,
        stage="running" if result["passed"] else "verification_failed",
        receipt_id=installed["receipt_id"].removesuffix(":installed")
        + (":running:" if result["passed"] else ":failed:")
        + host_sha,
        host_sha=host_sha,
        runtime_files_sha256=_digest(current["file_sha256"]),
        business_verification=evidence,
    )


def _retry_summary() -> dict[str, int]:
    return {"installed_reported": 0, "runtime_reported": 0, "pending": 0}


async def retry_delivery_receipts(request: Request, market_token: str) -> dict[str, int]:
    return await _retry(request, market_token, _retry_summary())


def employee_receipt_identity(request: Request) -> tuple[str, int] | None:
    """Resolve the actual logged-in market account, excluding administrative impersonation."""
    from app.application.private_delivery_sync import _identity

    try:
        return _identity(request)
    except _DELIVERY_ERRORS + (TypeError, ValueError):
        return None


def _employee_events(identity: tuple[str, int]) -> Path:
    owner, market_id = identity
    return _directory(f"{owner}:market:{market_id}:employee-install")


def _employee_content_identity(pid: str) -> str | None:
    from app.infrastructure.mods.employee_registry import _payload_files, get_employee_registry
    from app.infrastructure.mods.management.paths import trusted_child_path

    root = trusted_child_path(get_employee_registry().mods_root, "_employees", directory=True)
    target = trusted_child_path(root, pid, directory=True) if root else None
    files = _payload_files(Path(target)) if target else None
    return _digest({str(path): value for path, value in files.items()}) if files is not None else None


def _store_employee_event(identity: tuple[str, int], payload: dict[str, Any], content: str | None = None) -> None:
    # Unique observed event rather than a digest of a package: reinstallation is a new observation.
    directory = _employee_events(identity)
    _save(directory / (payload["receipt_id"] + ".json"), {
        "market_user_id": identity[1], "payload": payload,
        "local_content_identity": content, "reported": False,
    })


def record_employee_upload(identity: tuple[str, int], archive: Path, succeeded: bool) -> None:
    """Observe the actual signed upload result, never trust a package-supplied success flag."""
    from app.infrastructure.mods.artifact_constants import ARTIFACT_EMPLOYEE_PACK, normalize_artifact
    from app.infrastructure.mods.package_signing import verify_signed_package_bytes
    from app.infrastructure.mods.solution_employee_proof import verified_employee_archive
    from app.infrastructure.mods.package import ModPackageError, ModSignatureError
    from zipfile import BadZipFile

    try:
        verified = verify_signed_package_bytes(archive.read_bytes())
        manifest = verified["manifest"]
        pid, version, sha = manifest["id"], manifest["version"], verified["package_sha256"]
        if normalize_artifact(manifest) != ARTIFACT_EMPLOYEE_PACK or not _EMPLOYEE_ID.fullmatch(pid):
            return
        if not isinstance(version, str) or not version or len(version) > 96:
            return
        content = None
        if succeeded:
            from app.infrastructure.mods.employee_registry import get_employee_registry

            item = {"package_id": pid, "version": version, "sha256": sha}
            with get_employee_registry()._write_lock(pid):
                content = _employee_content_identity(pid)
                if not content or not verified_employee_archive(archive.resolve(), item):
                    return  # registration alone is not verified installed bytes
        _store_employee_event(identity, {
            "receipt_id": str(uuid4()), "artifact_id": pid, "installed_version": version,
            "package_sha256": sha, "stage": "installed" if succeeded else "install_failed",
            "observed_at": utc_now_iso_z(timespec="microseconds"),
        }, content)
    except (ModPackageError, ModSignatureError, BadZipFile, OSError, ValueError, KeyError, TypeError):
        logger.warning("Employee install receipt observation unavailable")


def prepare_employee_uninstall(request: Request, pid: str) -> tuple[tuple[str, int], dict[str, Any]] | None:
    """Only uninstall observations backed by this account's prior verified install event."""
    identity = employee_receipt_identity(request)
    if not identity:
        return None
    try:
        content = _employee_content_identity(pid)
        if not content:
            return None
        matches = []
        for path in _employee_events(identity).glob("*.json"):
            row = json.loads(path.read_text())
            payload = row["payload"]
            if payload["artifact_id"] == pid and payload["stage"] in ("installed", "uninstalled"):
                matches.append(row)
        if not matches:
            return None
        last = max(matches, key=lambda row: row["payload"]["observed_at"])
        if last["payload"]["stage"] != "installed" or last.get("local_content_identity") != content:
            return None
        return identity, last["payload"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def record_employee_uninstall(observation: tuple[tuple[str, int], dict[str, Any]] | None) -> None:
    if not observation:
        return
    identity, prior = observation
    try:
        _store_employee_event(identity, dict(prior, receipt_id=str(uuid4()), stage="uninstalled", observed_at=utc_now_iso_z(timespec="microseconds")))
    except (OSError, ValueError):
        logger.warning("Employee uninstall receipt observation unavailable")


async def _retry_employee_events(request: Request, market_token: str) -> None:
    from app.application.private_mod_delivery_artifacts import custom_delivery_remote_json
    from app.infrastructure.mods.state_lock import state_lock

    identity = employee_receipt_identity(request)
    if not identity:
        return
    directory = _employee_events(identity)
    try:
        with state_lock(directory):
            rows = []
            for path in directory.glob("*.json"):
                try:
                    row = json.loads(path.read_text())
                    if row.get("market_user_id") == identity[1] and not row.get("reported"):
                        rows.append((path, row))
                except (OSError, ValueError):
                    continue
            if not rows:
                return
            response = await custom_delivery_remote_json(market_token, _EMPLOYEE_RECEIPT_ENDPOINT + "/authorized")
            data = response.get("data") or {}
            if response.get("success") is not True or data.get("market_user_id") != identity[1]:
                return
            allowed = {
                (item.get("artifact_id"), item.get("installed_version"), item.get("package_sha256"))
                for item in data.get("artifacts", []) if isinstance(item, dict)
            }
            for path, row in sorted(rows, key=lambda pair: pair[1]["payload"]["observed_at"]):
                if employee_receipt_identity(request) != identity:
                    return
                payload = row["payload"]
                if set(payload) != {"receipt_id", "artifact_id", "installed_version", "package_sha256", "stage", "observed_at"}:
                    continue
                if (payload["artifact_id"], payload["installed_version"], payload["package_sha256"]) not in allowed:
                    continue
                result = await custom_delivery_remote_json(market_token, _EMPLOYEE_RECEIPT_ENDPOINT, method="POST", payload=payload)
                if (result.get("success") is True
                    and (result.get("data") or {}).get("receipt_id") == payload["receipt_id"]
                    and (result.get("data") or {}).get("verification_status") in {"pending_verification", "verified"}):
                    row["reported"] = True
                    _save(path, row)
    except _DELIVERY_ERRORS:
        logger.info("Employee install receipt delivery deferred")
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("Employee receipt queue unavailable")


async def _retry(request: Request, market_token: str, summary: dict[str, int]) -> dict[str, int]:
    from app.application.tenant_workspace_prefs import resolve_workspace_owner_id
    from app.infrastructure.auth.dependencies import get_logged_in_user
    from app.infrastructure.mods.state_lock import state_lock

    owner = resolve_workspace_owner_id(request, get_logged_in_user(request))
    if not owner or not market_token:
        return summary
    try:
        # Bound the extra work so unrelated module receipt retries still run.
        async with asyncio.timeout(1.5):
            await _retry_employee_events(request, market_token)
    except TimeoutError:
        pass
    try:
        with state_lock(_directory(owner)):
            return await _retry_owner_receipts(request, market_token, owner, summary)
    except OSError:
        # A parallel refresh already owns the retry; leave durable rows intact.
        summary["pending"] += 1
        return summary


async def retry_delivery_receipts_best_effort(
    request: Request, market_token: str
) -> dict[str, int]:

    summary = _retry_summary()
    try:
        async with asyncio.timeout(_INTERACTIVE_RETRY_SECONDS):
            return await _retry(request, market_token, summary)
    except _DELIVERY_ERRORS:
        summary["pending"] += 1
        summary["incomplete"] = 1
        return summary


def _confirmed_record(response: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    envelope = response.get("receipt", response)
    record = envelope.get("record") if isinstance(envelope, dict) else None
    if (
        not isinstance(record, dict)
        or record.get("receipt_id") != payload["receipt_id"]
        or record.get("stage") != payload["stage"]
    ):
        raise DeliveryRemoteError("商店未确认本次交付回执的标识与阶段")
    return record


async def _retry_owner_receipts(
    request: Request, market_token: str, owner: str, summary: dict[str, int]
) -> dict[str, int]:
    from app.application.private_mod_delivery_artifacts import (
        custom_delivery_remote_json,
    )
    from app.infrastructure.mods.install_receipts import read_verified_install

    directory = _directory(owner)
    paths = sorted(directory.glob("*.json"))
    marker = directory / ".retry-after"
    try:
        saved = json.loads(marker.read_text(encoding="utf-8"))
        after = saved.get("after") if isinstance(saved, dict) else None
    except (FileNotFoundError, ValueError):
        after = None
    if isinstance(after, str):
        # Compare names only. A removed receipt or obsolete marker still has a successor.
        start = bisect_right(paths, after, key=lambda path: path.name)
        paths = paths[start:] + paths[:start]
    for path in paths:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(row, dict) or not isinstance(row.get("payload"), dict):
                raise ValueError("Invalid delivery receipt")
            raw_ticket_id = row["ticket_id"]
            # JSON booleans and fractional numbers must not become ticket IDs.
            # Retain compatibility with historical integer strings.
            if type(raw_ticket_id) not in (int, str):
                raise ValueError("Invalid delivery ticket ID")
            ticket_id = int(raw_ticket_id)
            if ticket_id <= 0:
                raise ValueError("Invalid delivery ticket ID")
        except (OSError, ValueError, KeyError):
            summary["pending"] += 1
            continue
        if row.get("owner") != owner or row.get("failure_reported"):
            continue
        market = row.get("employee_market_id")
        if market and observe_employee(request, row["payload"].get("artifact_id"), inventory=True) != path.stem:
            summary["pending"] += 1
            continue
        if row["payload"].get("artifact_kind") != "module":
            # Legacy global employee installs never had owner-scoped installed
            # proof. Preserve their historical receipt without claiming success.
            if row.get("last_error") != "private_employee_runtime_mod_required":
                row["last_error"] = "private_employee_runtime_mod_required"
                _save(path, row)
            summary["pending"] += 1
            continue
        endpoint = f"/api/customer-service/custom-deliveries/{ticket_id}/installed"
        try:
            if not row.get("installed_reported"):
                payload = row["payload"]
                installed = read_verified_install(payload["artifact_id"])
                if (
                    not installed
                    or installed.get("owner_scope") != owner
                    or installed.get("package_sha256") != payload["package_sha256"]
                    or installed.get("package_version") != payload["installed_version"]
                ):
                    summary["pending"] += 1
                    continue
                response = await custom_delivery_remote_json(
                    market_token,
                    endpoint,
                    method="POST",
                    payload=row["payload"],
                )
                _confirmed_record(response, payload)
                row["installed_reported"] = True
                _save(path, row)
                summary["installed_reported"] += 1
            if not row.get("runtime_reported"):
                runtime = await _runtime_payload(request, row)
                if runtime is None:
                    summary["pending"] += 1
                    continue
                row["runtime_payload"] = runtime
                _save(path, row)
                response = await custom_delivery_remote_json(
                    market_token,
                    endpoint,
                    method="POST",
                    payload=runtime,
                )
                record = _confirmed_record(response, runtime)
                row["runtime_reported"] = record.get("verified") is True
                row["failure_reported"] = record.get("failure_recorded") is True
                row["runtime_response"] = response
                row.pop("last_error", None)
                _save(path, row)
                if row["runtime_reported"]:
                    summary["runtime_reported"] += 1
                elif not row["failure_reported"]:
                    summary["pending"] += 1
            try:
                if market and row.get("runtime_reported") and not await _report_usage(request, market_token, path, row, endpoint):
                    summary["pending"] += 1
            except _DELIVERY_ERRORS + (OSError, KeyError, ValueError, TypeError):
                summary["pending"] += 1
        except asyncio.CancelledError:
            # Only the scheduling hint changes. Remote side effects remain unknown;
            # replay uses the original signed receipt and existing confirmation state.
            _save(marker, {"after": path.name})
            raise
        except _DELIVERY_ERRORS as exc:
            row["last_error"] = type(exc).__name__
            _save(path, row)
            summary["pending"] += 1
    return summary


async def retry_delivery_receipts_for_session(session_id: str, market_token: str) -> dict[str, int]:
    """Use the just-authenticated host session; never infer an owner from a token."""
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/auth/login",
            "headers": [(b"x-session-id", session_id.encode("utf-8"))],
        }
    )
    from app.application.shared_issue_runtime import report_ready_issue_identities

    deadline = asyncio.get_running_loop().time() + _INTERACTIVE_RETRY_SECONDS
    summary = await retry_delivery_receipts_best_effort(request, market_token)
    if asyncio.get_running_loop().time() < deadline:
        try:
            async with asyncio.timeout_at(deadline):
                await report_ready_issue_identities(request)
        except TimeoutError:
            pass  # The next authenticated refresh can report outstanding issue identities.
    return summary


_USAGE = ("activated", "directory_visible", "opened", "first_used")


def _usage_file(owner, mid):
    return _directory(owner) / "employee-use" / (_digest(mid) + ".json")


def bind_employee_delivery(owner, market, manifest, receipt_id, ticket):
    """Only an actual successful ticket installation selects the active grant."""
    if not manifest.get("private_employee_runtime") or not market:
        return
    try:
        mid = manifest["id"]
        path = _usage_file(owner, mid)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        _save(path, {"market": int(market), "grant": receipt_id, "ticket": ticket})
    except (OSError, KeyError, TypeError, ValueError):
        logger.warning("Employee delivery binding unavailable")


def _save_observation(path, row, stage, run_id=""):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if path.exists():
        return
    if (stage == "first_used") != bool(run_id):
        raise ValueError("Missing execution identity")
    signer = Ed25519PrivateKey.from_private_bytes(Path(os.environ["XCAGI_USAGE_SIGNING_KEY_FILE"]).read_bytes())
    proof = {"at": utc_now_iso_z(timespec="microseconds"), "run_sha256": _digest(run_id) if run_id else ""}
    market = row["employee_market_id"]
    signed = ["employee-usage/v1", row["ticket_id"], market, row["payload"], stage, proof]
    proof["signature"] = signer.sign(bytes.fromhex(_digest(signed))).hex()
    _save(path, {"market": market, "proof": proof})


def observe_employee(request, mid, stage="", grant="", digest="", *, inventory=False, run_id=""):
    from app.mod_sdk.runtime_frontend import authorized_install

    try:
        identity = employee_receipt_identity(request)
        if not identity:
            return
        owner, market = identity
        path = _usage_file(owner, mid)
        if not path.is_file():
            return
        binding = json.loads(path.read_text())
        key = binding["grant"]
        if binding["market"] != market or not re.fullmatch("[a-f0-9]{64}", key):
            return
        install, manifest, scope = authorized_install(request, mid, inventory=inventory)
        row = json.loads((path.parent.parent / (key + ".json")).read_text())
        payload = row["payload"]
        if (scope != owner or row["owner"] != owner or row["ticket_id"] != binding["ticket"]
                or row.get("employee_market_id") != market or not manifest.get("private_employee_runtime")
                or not install.get("signature_verified") or install.get("owner_scope") != owner or manifest.get("scope") != "account"
                or payload["artifact_id"] != mid or payload["receipt_id"] != key + ":installed"
                or payload["package_sha256"] != install["package_sha256"]
                or payload["installed_version"] != install["package_version"]):
            return
        if inventory:
            return key
        if digest != install["package_sha256"] or install.get("runtime_status") != "running":
            return
        if not stage:
            return key
        if stage != "directory_visible" and grant != key:
            return
        active = path.parent / (key + ".activated")
        _save_observation(active, row, "activated")
        index = _USAGE.index(stage)
        event = path.parent / (key + "." + stage)
        if index and not (path.parent / (key + "." + _USAGE[index - 1])).is_file():
            return
        _save_observation(event, row, stage, run_id)
        return key
    except _DELIVERY_ERRORS + (OSError, KeyError, TypeError, ValueError):
        logger.warning("Employee usage observation unavailable")


async def _report_usage(request, token, path, row, endpoint):
    from app.application.private_mod_delivery_artifacts import custom_delivery_remote_json

    key = path.stem
    for stage in _USAGE:
        event = path.parent / "employee-use" / (key + "." + stage)
        if not event.is_file():
            break
        if stage in row.get("usage_reported", []):
            continue
        observation = json.loads(event.read_text())
        market = observation["market"]
        original = row["payload"]
        if (employee_receipt_identity(request) != (row["owner"], market)
                or observe_employee(request, original["artifact_id"], digest=original["package_sha256"]) != key):
            return False
        payload = {k: original[k] for k in ("artifact_kind", "artifact_id", "installed_version",
                   "package_sha256", "host", "host_sha", "client_instance_id", "receipt_token")}
        payload.update(stage=stage, receipt_id=key + ":" + stage, usage_proof=observation["proof"])
        reply = await custom_delivery_remote_json(token, endpoint, method="POST", payload=payload)
        record = _confirmed_record(reply, payload)
        if (record.get("owner_user_id") != market or record.get("install_id") != original["receipt_id"]
                or record.get("observed_at") != observation["proof"]["at"]
                or record.get("run_sha256") != observation["proof"]["run_sha256"]
                or record.get("id") != original["artifact_id"] or record.get("version") != original["installed_version"]
                or any(record.get(k) != original[k] for k in ("package_sha256", "client_instance_id"))):
            return False
        row.setdefault("usage_reported", []).append(stage)
        _save(path, row)
    return True


async def flush_employee_usage(request: Request) -> None:
    from app.application.private_mod_delivery_context import _private_delivery_market_token

    try:
        async with asyncio.timeout(_INTERACTIVE_RETRY_SECONDS):
            token = await _private_delivery_market_token(request)
            if token:
                await retry_delivery_receipts_best_effort(request, token)
    except _DELIVERY_ERRORS + (TimeoutError,):
        logger.info("Employee usage sync deferred")
