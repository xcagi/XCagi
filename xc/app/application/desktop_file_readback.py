"""Verify a Save As result at a host-issued, previously absent desktop output slot."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path

from app.application.agent_orchestrator.artifact_files import (
    _read_artifact,
    artifact_path,
    read_verified_run_file,
    store_scoped_run_file,
)
from app.application.shipment_excel_elt_security import _open_directory_under_root
from app.domain.autonomy.computer_use_policy import desktop_readback_failure
from app.domain.browser_receipt import download_display_name, evidence_hash
from app.utils.operational_errors import RECOVERABLE_ERRORS
from app.utils.path_io import path_utils

_SAVE_STEPS = [{"action": "type_output_path"}, {"action": "press", "keys": ["enter"]}]


def supports_native_save_as() -> bool:
    # The full-path filename field exists in the Windows common dialog and X11 Tk dialog.
    # macOS uses a separate AX-identified NSSavePanel and a scoped folder sheet.
    return platform.system() in {"Windows", "Linux"}


def output_file_condition(steps: list, verification: dict | None) -> dict | None:
    if not isinstance(verification, dict) or "output_file" not in verification:
        return None
    condition = verification["output_file"]
    if (
        steps != _SAVE_STEPS
        or set(verification) != {"output_file"}
        or not isinstance(condition, dict)
        or set(condition) != {"name", "size_bytes", "sha256"}
        or type(condition["size_bytes"]) is not int
        or not 1 <= condition["size_bytes"] <= 1024 * 1024
        or not isinstance(condition["sha256"], str)
        or not re.fullmatch(r"[a-f0-9]{64}", condition["sha256"])
        or not isinstance(condition["name"], str)
    ):
        raise ValueError("Invalid desktop Save As contract")
    name = condition["name"]
    suffix = Path(name).suffix.lower()
    if suffix not in {".txt", ".csv"} or download_display_name(name, "output" + suffix) != name:
        raise ValueError("Invalid desktop text or CSV display name")
    return condition


def allocate_output_path(
    condition: dict, binding: dict, owner: str, *, native_panel: bool = False
) -> Path:
    root = Path(path_utils.get_app_data_dir()).resolve()
    folder = root / "computer-use" / owner / "save-as"
    folder_fd = _open_directory_under_root(root, folder, create=True)
    try:
        if native_panel:
            # NSSavePanel exposes the selected folder's basename. Give this approved
            # action a fresh, exclusive directory, recognizable after native navigation.
            token = "xcagi-" + secrets.token_hex(16)
            os.mkdir(token, mode=0o700, dir_fd=folder_fd)
            folder = folder / token
    finally:
        os.close(folder_fd)
    # Each approved call owns exactly one previously absent file. User strings are never paths.
    filename = evidence_hash(
        [binding["scope"]["run_id"], binding["call_id"], binding["input_sha256"]]
    )
    path = folder / (filename + Path(condition["name"]).suffix.lower())
    artifact_id = Path(condition["name"]).suffix[1:].lower() + "_" + condition["sha256"][:32]
    for destination in (path, artifact_path(binding["scope"]["run_id"], artifact_id)):
        try:
            _read_artifact(destination, max_bytes=0)
        except FileNotFoundError:
            continue
        raise ValueError("desktop output slot is occupied")
    return path


def finish_output_file(
    result: dict, condition: dict, path: Path, context: dict, cancelled: Callable[[], bool]
) -> dict:
    failure = desktop_readback_failure(result, len(_SAVE_STEPS))
    if failure is not None:
        return failure
    deadline = time.monotonic() + 2
    while not cancelled():
        try:
            content = _read_artifact(path, max_bytes=condition["size_bytes"])
            if (
                len(content) == condition["size_bytes"]
                and hashlib.sha256(content).hexdigest() == condition["sha256"]
            ):
                artifact = store_scoped_run_file(content, name=condition["name"], context=context)
                return {
                    **result,
                    "success": True,
                    "verified": True,
                    "status": "verified",
                    "artifacts": [artifact],
                    "verification": {
                        "scope": "desktop_output_file",
                        "observed_at": time.time(),
                        "initially_absent": True,
                        "application_working_copy_retained": True,
                        "business_effect_verified": False,
                    },
                }
        except FileNotFoundError:
            pass  # The native application may still be saving.
        except (PermissionError,) + RECOVERABLE_ERRORS:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(remaining, 0.15))
    return {
        **result,
        "verification": {"scope": "desktop_output_file", "business_effect_verified": False},
    }


def verify_output_artifact(
    condition: dict, artifacts: list, context: dict, binding: dict
) -> dict | None:
    if not isinstance(artifacts, list) or len(artifacts) != 1 or not isinstance(artifacts[0], dict):
        return None
    artifact = artifacts[0]
    metadata = artifact.get("metadata") or {}
    expected = {
        "run_id": binding["scope"]["run_id"],
        "owner_user_id": str(context["user_id"]),
        "tenant_id": str(context["tenant_id"]),
        "step_id": binding["step_id"],
        "node_id": binding["node_id"],
        "call_id": binding["call_id"],
        "params_sha256": binding["input_sha256"],
        "size_bytes": condition["size_bytes"],
        "sha256": condition["sha256"],
    }
    if (
        artifact.get("artifact_type") != "file"
        or artifact.get("name") != condition["name"]
        or not isinstance(metadata, dict)
        or any(metadata.get(k) != v for k, v in expected.items())
        or artifact.get("artifact_id")
        != Path(condition["name"]).suffix[1:].lower() + "_" + condition["sha256"][:32]
    ):
        return None
    read_verified_run_file(expected["run_id"], artifact, max_bytes=condition["size_bytes"])
    return {
        "artifact_id": artifact["artifact_id"],
        "sha256": expected["sha256"],
        "size_bytes": expected["size_bytes"],
    }
