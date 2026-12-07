"""Para task state, device recovery and merge request transport."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from modstore_server.operational_errors import RECOVERABLE_ERRORS
from modstore_server.para_device_availability import tool_is_occupied

from . import config, para_auth, workspace


def _fetch_para_task_report_excerpt(
    task_id: Optional[str],
    subtask_id: Optional[str],
    limit: int = 8000,
) -> str:
    if not task_id:
        return ""
    api_base = os.environ.get("MODSTORE_PARA_API_BASE", "").strip()
    if not api_base:
        return ""
    try:
        headers = para_auth._guest_auth_headers(api_base)
        with httpx.Client(
            timeout=20.0, trust_env=False, verify=para_auth._para_tls_verify()
        ) as client:
            resp = client.get(f"{api_base.rstrip('/')}/api/tasks/{task_id}", headers=headers)
            resp.raise_for_status()
            task = (resp.json() or {}).get("task") or {}
    except RECOVERABLE_ERRORS:
        config.logger.warning("failed to fetch Para task report logs")
        return ""
    chunks: List[str] = []
    for subtask in task.get("subTasks") or task.get("subtasks") or []:
        if subtask_id and str(subtask.get("id")) != str(subtask_id):
            continue
        for log in subtask.get("logs") or []:
            content = str(log.get("content") or "").strip()
            if content:
                chunks.append(content)
    return "\n".join(chunks)[-limit:]


def _fetch_para_task_state(api_base: str, task_id: str) -> Dict[str, Any]:
    headers = para_auth._guest_auth_headers(api_base)
    with httpx.Client(timeout=20.0, trust_env=False, verify=para_auth._para_tls_verify()) as client:
        resp = client.get(f"{api_base.rstrip('/')}/api/tasks/{task_id}", headers=headers)
        resp.raise_for_status()
        task = (resp.json() or {}).get("task") or {}
    return task if isinstance(task, dict) else {}


def _kickstart_para_agent() -> Dict[str, Any]:
    if not config._env_bool("MODSTORE_SELF_MAINTENANCE_KICKSTART_PARA_AGENT", True):
        return {"attempted": False, "reason": "disabled"}
    import sys

    if sys.platform != "darwin":
        return {
            "attempted": False,
            "reason": f"platform {sys.platform} not supported (launchctl is macOS only)",
        }
    label = os.environ.get(
        "MODSTORE_PARA_AGENT_LAUNCHD_LABEL", "com.xcmax.para-main-agent.watchdog"
    )
    target = f"gui/{os.getuid()}/{label}"
    domain = f"gui/{os.getuid()}"
    plist = Path(
        os.environ.get("MODSTORE_PARA_AGENT_LAUNCHD_PLIST")
        or str(Path.home() / "Library/LaunchAgents" / f"{label}.plist")
    )
    try:
        output = workspace._run_cmd(["launchctl", "kickstart", "-k", target], timeout=30)
        return {"attempted": True, "ok": True, "output": output, "target": target}
    except RECOVERABLE_ERRORS as first_exc:
        bootstrap_result: Dict[str, Any] = {"attempted": False}
        if plist.exists():
            try:
                bootstrap_output = workspace._run_cmd(
                    ["launchctl", "bootstrap", domain, str(plist)], timeout=30
                )
                bootstrap_result = {
                    "attempted": True,
                    "ok": True,
                    "output": bootstrap_output,
                    "plist": str(plist),
                }
            except RECOVERABLE_ERRORS as bootstrap_exc:
                bootstrap_text = str(bootstrap_exc)
                bootstrap_result = {
                    "attempted": True,
                    "error": bootstrap_text,
                    "ok": "already bootstrapped" in bootstrap_text.lower(),
                    "plist": str(plist),
                }
        try:
            output = workspace._run_cmd(["launchctl", "kickstart", "-k", target], timeout=30)
            return {
                "attempted": True,
                "bootstrap": bootstrap_result,
                "ok": True,
                "output": output,
                "target": target,
            }
        except RECOVERABLE_ERRORS as second_exc:
            config.logger.warning(
                "failed to bootstrap/kickstart Para agent first_error_type=%s second_error_type=%s",
                type(first_exc).__name__,
                type(second_exc).__name__,
            )
            return {
                "attempted": True,
                "bootstrap": bootstrap_result,
                "error": str(second_exc),
                "first_error": str(first_exc),
                "ok": False,
                "target": target,
            }


def _wait_for_para_device_online() -> Dict[str, Any]:
    api_base = os.environ.get("MODSTORE_PARA_API_BASE", "").strip()
    device_id = os.environ.get("MODSTORE_PARA_DEVICE_ID", "").strip()
    if not api_base or not device_id:
        return {"online": False, "reason": "missing_para_api_base_or_device_id"}
    timeout_sec = max(0, config._env_int("MODSTORE_SELF_MAINTENANCE_DEVICE_ONLINE_WAIT_SEC", 60))
    poll_sec = max(1, config._env_int("MODSTORE_SELF_MAINTENANCE_DEVICE_ONLINE_POLL_SEC", 5))
    deadline = time.monotonic() + timeout_sec
    last_status: Dict[str, Any] = {}
    last_error = ""
    headers: Optional[Dict[str, str]] = None
    kickstart_result: Optional[Dict[str, Any]] = None
    while True:
        try:
            if headers is None:
                headers = para_auth._guest_auth_headers(api_base)
            with httpx.Client(
                timeout=15.0, trust_env=False, verify=para_auth._para_tls_verify()
            ) as client:
                resp = client.get(f"{api_base.rstrip('/')}/api/devices", headers=headers)
                if resp.status_code in {401, 403}:
                    headers = None
                    para_auth._PARA_GUEST_AUTH_CACHE.pop(api_base.rstrip("/"), None)
                    raise RuntimeError(f"device status auth failed: {resp.status_code}")
                resp.raise_for_status()
                payload = resp.json() or {}
            devices = payload.get("devices") if isinstance(payload, dict) else payload
            if not isinstance(devices, list):
                devices = []
            target = None
            for item in devices:
                if isinstance(item, dict) and str(item.get("id") or "") == device_id:
                    target = item
                    break
            if target is None:
                last_status = {"reason": "device_not_found", "device_id": device_id}
            else:
                status = str(target.get("status") or "").lower()
                online = bool(target.get("online")) or status == "online"
                codex_tool = {}
                tools = target.get("tools")
                if isinstance(tools, list):
                    for tool in tools:
                        if isinstance(tool, dict) and str(tool.get("toolName") or "") == "codex":
                            codex_tool = tool
                            break
                occupied = tool_is_occupied(codex_tool)
                last_status = {
                    "codex_tool": codex_tool,
                    "device_id": device_id,
                    "name": target.get("name"),
                    "online": online,
                    "busy": occupied,
                    "status": target.get("status"),
                }
                if online and not occupied:
                    return {**last_status, "reason": "online"}
                if not online and not occupied and kickstart_result is None:
                    kickstart_result = _kickstart_para_agent()
                    headers = None
        except RECOVERABLE_ERRORS as exc:
            last_error = str(exc)
            if not last_status.get("busy") and kickstart_result is None:
                kickstart_result = _kickstart_para_agent()
                headers = None
        if time.monotonic() >= deadline:
            return {
                **last_status,
                "error": last_error,
                "kickstart": kickstart_result,
                "online": bool(last_status.get("online")),
                "reason": (
                    "device_busy_wait_timeout"
                    if last_status.get("busy")
                    else "device_online_wait_timeout"
                ),
                "timeout_sec": timeout_sec,
            }
        time.sleep(poll_sec)


def _mark_para_task_merged(*, api_base: str, task_id: str, merge_sha: str) -> Dict[str, Any]:
    headers = para_auth._guest_auth_headers(api_base)
    with httpx.Client(timeout=30.0, trust_env=False, verify=para_auth._para_tls_verify()) as client:
        resp = client.post(
            f"{api_base.rstrip('/')}/api/tasks/{task_id}/merge",
            headers=headers,
            json={"merge_commit_sha": merge_sha},
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, dict):
            raise ValueError("Para merge response must be a JSON object")
        return payload


def _request_para_task_merge(*, api_base: str, task_id: str) -> Dict[str, Any]:
    """Queue the already-pushed Para workspace only after loop gates pass.

    The CVM cannot reach GitHub directly, while the Para worker on the Mac can.
    Keeping this request here makes review, QA and ``autonomy_guard`` the sole
    authorization path; the device agent only prepares and pushes the branch.
    """
    workspace_root = (
        os.environ.get("MODSTORE_PARA_WORKSPACE_ROOT")
        or "/Users/a4243342/XCMAX-runtime/para-main-agent/workspace"
    ).strip()
    workspace_path = str(Path(workspace_root).expanduser() / task_id)
    headers = para_auth._guest_auth_headers(api_base)
    with httpx.Client(timeout=30.0, trust_env=False, verify=para_auth._para_tls_verify()) as client:
        resp = client.post(
            f"{api_base.rstrip('/')}/api/tasks/{task_id}/request-merge",
            headers=headers,
            json={"workspace_path": workspace_path, "auto_merge": True},
        )
        resp.raise_for_status()
        payload = resp.json()
    return {
        "ok": True,
        "para_response": payload,
        "reason": "merge_requested_after_loop_risk_gate",
        "workspace_path": workspace_path,
    }
