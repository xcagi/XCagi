"""Apply optional kernel network isolation before the original SDK stdio launch."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

from app.application.tool_execution_deadline import remaining_invocation_seconds
from app.infrastructure.mcp.config import McpServerConfig
from app.infrastructure.mcp.persistent_sessions import McpSessionError

_EXEC_SPEC = "XCAGI_MCP_ISOLATED_EXEC_SPEC"
_EXEC = (
    "import json,os; "
    f"command,args,env=json.loads(os.environ.pop('{_EXEC_SPEC}')); "
    "os.environ.update(env); os.execvpe(command,[command,*args],os.environ)"
)


def _trusted_unshare() -> str:
    for candidate in ("/usr/bin/unshare", "/bin/unshare"):
        try:
            path = Path(candidate).resolve(strict=True)
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or not info.st_mode & stat.S_IXUSR:
                continue
            # A read-only mount directly below / cannot be replaced by a user
            # who owns the container root. A chmod-only read-only file cannot
            # establish this boundary; use the kernel's mount flags.
            system_root = Path(path.anchor, path.parts[1])
            mounted_readonly = system_root.is_mount() and bool(
                os.statvfs(system_root).f_flag & os.ST_RDONLY
            )
            # Do not select a wrapper from the service's PATH or a writable parent.
            for parent in (path, *path.parents):
                if parent == Path(path.anchor) and mounted_readonly:
                    continue
                owner = parent.stat()
                # A mapped container may expose an immutable system installation
                # as an unmapped UID. A different UID on a writable mount is not
                # trusted, even if this user currently cannot write it.
                trusted_owner = owner.st_uid == 0 or (
                    bool(os.statvfs(parent).f_flag & os.ST_RDONLY)
                    and owner.st_uid != os.geteuid()
                    and not os.access(parent, os.W_OK)
                )
                if not trusted_owner or owner.st_mode & 0o022:
                    break
            else:
                return str(path)
        except OSError:
            continue
    raise McpSessionError("mcp_network_policy_unavailable")


def stdio_command(config: McpServerConfig) -> tuple[str, list[str], dict[str, str] | None]:
    if config.network_policy == "inherit":
        return config.command, list(config.args), dict(config.env) or None
    if config.network_policy != "deny":
        raise McpSessionError("mcp_network_policy_invalid")
    if config.transport != "stdio" or sys.platform != "linux" or not sys.executable:
        raise McpSessionError("mcp_network_policy_unsupported")
    from mcp.client.stdio import get_default_environment

    command = _trusted_unshare()
    prefix = ["--user", "--map-current-user", "--net", "--"]
    timeout = min(3.0, remaining_invocation_seconds(config.timeout_seconds))
    if timeout <= 0:
        raise McpSessionError("mcp_session_deadline_exceeded")
    try:
        probe = subprocess.run(
            [command, *prefix, sys.executable, "-I", "-S", "-c", "pass"],
            env=get_default_environment(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise McpSessionError("mcp_network_policy_failed") from exc
    if probe.returncode:
        raise McpSessionError("mcp_network_policy_failed")
    # Service-controlled loader variables take effect only AFTER entering the
    # namespace. Passing them to unshare itself would execute before isolation.
    environment = {_EXEC_SPEC: json.dumps([config.command, list(config.args), config.env])}
    return command, [*prefix, sys.executable, "-I", "-S", "-c", _EXEC], environment
