"""MCP 服务器配置：默认离线、无配置即停用。

配置文件（``XCAGI_MCP_SERVERS_FILE`` 可覆盖）：

```json
{
  "servers": {
    "filesystem": {
      "transport": "stdio",
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
      "env": {},
      "timeout_seconds": 20,
      "discovery_timeout_seconds": 5
    },
    "remote": {
      "transport": "http",
      "url": "https://example.com/mcp",
      "headers": {"Authorization": "Bearer ..."}
    }
  }
}
```

本地 stdio 服务可选 ``network_policy: "deny"``，在 Linux 用户/网络命名空间
中启动，连同子进程阻止访问宿主 IP 网络；不提供文件隔离。缺省 ``inherit``
保持原行为。系统不支持、隔离无法建立或远端 HTTP 误用 deny 时明确拒绝。
"""

from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

_ENV_ENABLED = "XCAGI_MCP_ENABLED"
_ENV_CONFIG = "XCAGI_MCP_SERVERS_FILE"
_DEFAULT_TIMEOUT = 20.0


@dataclass(frozen=True)
class McpServerConfig:
    name: str
    transport: str = "stdio"
    command: str = ""
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    auth: dict[str, str] = field(default_factory=dict)
    timeout_seconds: float = _DEFAULT_TIMEOUT
    # Local operator trust, never inferred from a remote name/readOnlyHint.
    # Keep empty unless exact action names have been reviewed as side-effect free.
    read_only_tools: tuple[str, ...] = ()
    # Stateful tools keep one official SDK connection per authenticated run.
    session_mode: str = "stateless"
    session_idle_seconds: float = 300.0
    max_sessions: int = 8
    # Only these operator-reviewed actions may open a fresh stateful session.
    session_start_tools: tuple[str, ...] = ()
    browser: bool = False
    allowed_tools: tuple[str, ...] | None = None
    # Optional OS-enforced isolation for a local stdio process and its children.
    network_policy: str = "inherit"
    # Optional discovery-only budget; absent preserves the original deadline.
    discovery_timeout_seconds: float | None = None


def mcp_enabled() -> bool:
    return str(os.environ.get(_ENV_ENABLED) or "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def default_config_path() -> Path:
    override = str(os.environ.get(_ENV_CONFIG) or "").strip()
    if override:
        return Path(override).expanduser()
    from app.utils.path_io.path_utils import get_resource_path

    return Path(get_resource_path("config", "mcp_servers.json"))


def _server_config(name: str, raw: object) -> McpServerConfig | None:
    if not isinstance(raw, dict):
        return None
    transport = str(raw.get("transport") or "stdio").strip().lower()
    if transport not in {"stdio", "http"}:
        logger.warning("MCP 服务器 %s 的传输方式不支持：%s", name, transport)
        return None
    network_policy = raw.get("network_policy", "inherit")
    if not isinstance(network_policy, str) or network_policy not in {"inherit", "deny"} or (
        network_policy == "deny" and transport != "stdio"
    ):
        logger.warning("MCP 服务器 %s 的 network_policy 配置无效", name)
        return None
    command = str(raw.get("command") or "").strip()
    url = str(raw.get("url") or "").strip()
    if transport == "stdio" and not command:
        logger.warning("MCP 服务器 %s 缺少 command", name)
        return None
    if transport == "http" and not url:
        logger.warning("MCP 服务器 %s 缺少 url", name)
        return None
    raw_args = raw.get("args") or []
    args = tuple(str(item) for item in raw_args) if isinstance(raw_args, list) else ()
    raw_env = raw.get("env") or {}
    env = {str(k): str(v) for k, v in raw_env.items()} if isinstance(raw_env, dict) else {}
    raw_headers = raw.get("headers") or {}
    headers = (
        {str(k): str(v) for k, v in raw_headers.items()} if isinstance(raw_headers, dict) else {}
    )
    raw_auth = raw.get("auth") or {}
    auth = {str(k): str(v) for k, v in raw_auth.items()} if isinstance(raw_auth, dict) else {}
    if auth and not (auth.get("token_url") and auth.get("client_id")):
        logger.warning("MCP 服务器 %s 的 auth 配置缺少 token_url/client_id", name)
        auth = {}
    try:
        timeout = float(raw.get("timeout_seconds") or _DEFAULT_TIMEOUT)
    except OverflowError:
        logger.warning("MCP 服务器 %s 的超时必须为有限值", name)
        return None
    except (TypeError, ValueError):
        timeout = _DEFAULT_TIMEOUT
    discovery_timeout = None
    # JSON round-trips the optional dataclass value as null; inherit the old deadline.
    if raw.get("discovery_timeout_seconds") is not None:
        value = raw["discovery_timeout_seconds"]
        if type(value) not in (int, float) or not 1 <= value <= 120:
            logger.warning("MCP 服务器 %s 的 discovery_timeout_seconds 配置无效", name)
            return None
        discovery_timeout = float(value)
    session_mode = str(raw.get("session_mode") or "stateless").strip().lower()
    if session_mode not in {"stateless", "persistent"}:
        logger.warning("MCP 服务器 %s 的会话模式不支持：%s", name, session_mode)
        return None
    try:
        idle = float(raw.get("session_idle_seconds", 300.0))
        max_sessions = int(raw.get("max_sessions", 8))
    except (TypeError, ValueError, OverflowError):
        logger.warning("MCP 服务器 %s 的会话限制无效", name)
        return None
    if not math.isfinite(timeout) or not math.isfinite(idle):
        logger.warning("MCP 服务器 %s 的超时必须为有限值", name)
        return None
    allowed = raw.get("allowed_tools")
    if "allowed_tools" in raw and (
        not isinstance(allowed, list)
        or any(not isinstance(item, str) or not item or item != item.strip() for item in allowed)
        or len(set(allowed)) != len(allowed)
    ):
        logger.warning("MCP 服务器 %s 的 allowed_tools 配置无效", name)
        return None
    return McpServerConfig(
        allowed_tools=None if allowed is None else tuple(allowed),
        name=name,
        transport=transport,
        command=command,
        args=args,
        env=env,
        url=url,
        headers=headers,
        auth=auth,
        timeout_seconds=max(1.0, min(120.0, timeout)),
        read_only_tools=(
            tuple(item for item in raw.get("read_only_tools", []) if isinstance(item, str) and item)
            if isinstance(raw.get("read_only_tools"), list)
            else ()
        ),
        session_mode=session_mode,
        session_idle_seconds=max(1.0, min(3600.0, idle)),
        max_sessions=max(1, min(32, max_sessions)),
        session_start_tools=(
            tuple(
                item
                for item in raw.get("session_start_tools", [])
                if isinstance(item, str) and item
            )
            if isinstance(raw.get("session_start_tools"), list)
            else ()
        ),
        browser=raw.get("browser") is True,
        network_policy=network_policy,
        discovery_timeout_seconds=discovery_timeout,
    )


def load_server_configs(path: Path | None = None) -> list[McpServerConfig]:
    """读取并校验服务器配置；文件缺失或损坏时返回空列表。"""
    if not mcp_enabled():
        return []
    target = path or default_config_path()
    if not target.is_file():
        return []
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("MCP 配置读取失败（已停用外部工具）：%s", exc)
        return []
    raw_servers = payload.get("servers") if isinstance(payload, dict) else None
    if not isinstance(raw_servers, dict):
        return []
    configs: list[McpServerConfig] = []
    for name, raw in raw_servers.items():
        config = _server_config(str(name), raw)
        if config is not None:
            configs.append(config)
    return configs


__all__ = [
    "McpServerConfig",
    "default_config_path",
    "load_server_configs",
    "mcp_enabled",
]
