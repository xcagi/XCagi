"""Unit tests for Windows runtime state permissions, lock compatibility, and MAX_PATH limits."""

from __future__ import annotations

import hashlib
import importlib
import json
import sys
import types
from pathlib import Path

import pytest


def _ensure_minimal_httpx() -> None:
    """Stub httpx only when optional network client isn't installed in minimal test env."""
    try:
        importlib.import_module("httpx")
        return
    except ImportError:
        pass
    mod = types.ModuleType("httpx")
    mod.HTTPError = type("HTTPError", (Exception,), {})
    mod.RequestError = type("RequestError", (mod.HTTPError,), {})
    mod.TransportError = type("TransportError", (mod.RequestError,), {})
    mod.NetworkError = type("NetworkError", (mod.TransportError,), {})
    mod.ConnectError = type("ConnectError", (mod.NetworkError,), {})
    mod.TimeoutException = type("TimeoutException", (mod.TransportError,), {})
    mod.ConnectTimeout = type("ConnectTimeout", (mod.TimeoutException,), {})
    mod.ReadTimeout = type("ReadTimeout", (mod.TimeoutException,), {})
    mod.RemoteProtocolError = type("RemoteProtocolError", (mod.TransportError,), {})
    mod.HTTPStatusError = type("HTTPStatusError", (mod.HTTPError,), {})
    mod.Client = type("Client", (), {})
    mod.AsyncClient = type("AsyncClient", (), {})
    mod.BaseTransport = type("BaseTransport", (), {})
    mod.AsyncBaseTransport = type("AsyncBaseTransport", (), {})
    mod.HTTPTransport = type("HTTPTransport", (), {"__init__": lambda self, *a, **kw: None})
    mod.AsyncHTTPTransport = type("AsyncHTTPTransport", (), {"__init__": lambda self, *a, **kw: None})
    mod.Timeout = type("Timeout", (), {"__init__": lambda self, *a, **kw: None})
    sys.modules["httpx"] = mod


def _ensure_minimal_httpx_sse() -> None:
    try:
        importlib.import_module("httpx_sse")
        return
    except ImportError:
        pass
    mod = types.ModuleType("httpx_sse")
    mod.EventSource = type("EventSource", (), {})
    sys.modules["httpx_sse"] = mod


def _ensure_minimal_agent_task_context() -> None:
    try:
        importlib.import_module("app.application.agent_task_context")
        return
    except ImportError:
        pass
    mod = types.ModuleType("app.application.agent_task_context")
    mod.authenticated_task_owner = lambda user_id, context=None: str(user_id)
    sys.modules["app.application.agent_task_context"] = mod


_ensure_minimal_httpx()
_ensure_minimal_httpx_sse()
_ensure_minimal_agent_task_context()

from app.application.agent_runtime import chat, configuration
from app.infrastructure.xiaox import policy, qualification, transport


def test_private_directory_skips_chmod_on_windows_and_runs_on_posix(tmp_path, monkeypatch):
    chmod_calls: list[int] = []
    orig_chmod = Path.chmod

    def fake_chmod(self: Path, mode: int, *args, **kwargs):
        chmod_calls.append(mode)
        return orig_chmod(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "chmod", fake_chmod)

    win_os = types.SimpleNamespace(name="nt")
    monkeypatch.setattr(configuration, "os", win_os)
    win_dir = tmp_path / "win-private"
    assert configuration._private_directory(win_dir) == win_dir
    assert win_dir.is_dir()
    assert chmod_calls == []

    posix_os = types.SimpleNamespace(name="posix")
    monkeypatch.setattr(configuration, "os", posix_os)
    posix_dir = tmp_path / "posix-private"
    assert configuration._private_directory(posix_dir) == posix_dir
    assert chmod_calls == [0o700]


def test_state_and_chat_locks_adapt_options_by_platform(tmp_path, monkeypatch):
    recorded: list[tuple[Path, dict]] = []

    class FakeFileLock:
        def __init__(self, path: Path, **kwargs):
            recorded.append((path, kwargs))

    monkeypatch.setattr(configuration, "FileLock", FakeFileLock)
    monkeypatch.setattr(chat, "FileLock", FakeFileLock)

    lock_file = tmp_path / "setup.lock"

    monkeypatch.setattr(configuration, "os", types.SimpleNamespace(name="nt"))
    monkeypatch.setattr(chat, "os", types.SimpleNamespace(name="nt"))
    configuration._state_file_lock(lock_file)
    chat._chat_file_lock(lock_file)
    assert recorded == [
        (lock_file, {"timeout": 0, "preserve_lock_file": True}),
        (lock_file, {"timeout": 0, "preserve_lock_file": True}),
    ]

    # Fallback when FileLock signature rejects preserve_lock_file.
    recorded.clear()

    class LegacyFileLock:
        def __init__(self, path: Path, timeout: int = 0, mode: int | None = None):
            recorded.append((path, {"timeout": timeout, "mode": mode}))

    monkeypatch.setattr(configuration, "FileLock", LegacyFileLock)
    monkeypatch.setattr(chat, "FileLock", LegacyFileLock)
    configuration._state_file_lock(lock_file)
    chat._chat_file_lock(lock_file)
    assert recorded == [
        (lock_file, {"timeout": 0, "mode": None}),
        (lock_file, {"timeout": 0, "mode": None}),
    ]

    # POSIX restores mode=0o600.
    recorded.clear()
    monkeypatch.setattr(configuration, "os", types.SimpleNamespace(name="posix"))
    monkeypatch.setattr(chat, "os", types.SimpleNamespace(name="posix"))
    configuration._state_file_lock(lock_file)
    chat._chat_file_lock(lock_file)
    assert recorded == [
        (lock_file, {"timeout": 0, "mode": 0o600}),
        (lock_file, {"timeout": 0, "mode": 0o600}),
    ]


def test_account_runtime_inputs_uses_short_paths_and_preserves_legacy_state(tmp_path, monkeypatch):
    # Simulate a typical long Windows userData/state base path (~70 chars).
    long_base = tmp_path / "Users" / "Administrator" / "AppData" / "Roaming" / "XCAGI" / "state"
    long_base.mkdir(parents=True)
    monkeypatch.setattr(configuration, "get_desktop_state_dir", lambda create=False: str(long_base))

    route = policy.ModelRoute(
        base_url="https://gateway.example.com/v1",
        model="deepseek-chat",
        provider_id="deepseek",
        upstream_vendor="deepseek",
        context_window=65536,
        max_output_tokens=4096,
    )
    connection = types.SimpleNamespace(platform_url="https://platform.example.com")
    prepared = types.SimpleNamespace(connection=connection, route=route)
    monkeypatch.setattr(configuration, "_account_connection", lambda owner: connection)
    monkeypatch.setattr(configuration, "validate_demo_destination", lambda conn: None)
    monkeypatch.setattr(configuration, "enterprise_model_for_actor", lambda owner: None)
    monkeypatch.setattr(configuration, "_prepared_route", lambda conn, sel: prepared)
    monkeypatch.setattr(configuration, "_model_route", lambda r: route)
    host = {"git_sha": "a" * 40, "system": "Windows", "machine": "AMD64"}
    monkeypatch.setattr(configuration, "qualification_host_identity", lambda: host)

    settings, scope, _, _ = configuration._account_runtime_inputs("42")
    assert len(scope) == 24
    # Relative qualification_file under long_base stays far below Windows 260 MAX_PATH.
    rel_len = len(str(settings.qualification_file.relative_to(long_base)))
    # Typical Windows prefix len("C:\\Users\\Administrator\\AppData\\Roaming\\XCAGI\\state\\") ~ 51 chars
    assert 51 + rel_len + len("\\attempt-0123456789abcdef\\evidence.json") < 200

    # Existing legacy 64-char scope + qualifications/<route>/<host> directories are preserved.
    scope_full = hashlib.sha256(b"https://platform.example.com\x0042").hexdigest()
    host_key = hashlib.sha256(json.dumps(host, sort_keys=True).encode()).hexdigest()
    legacy_root = long_base / "codex-runtime" / scope_full
    legacy_ev = legacy_root / "qualifications" / route.identity / host_key
    legacy_ev.mkdir(parents=True)

    legacy_settings, legacy_scope, _, _ = configuration._account_runtime_inputs("42")
    assert legacy_scope == scope_full
    assert legacy_settings.runtime_root == legacy_root
    assert legacy_settings.qualification_file.parent == legacy_ev


def test_xiaox_transport_uses_short_scope_hash_and_preserves_legacy(tmp_path):
    cfg = transport.XiaoxTransportConfig(
        runtime_root=tmp_path,
        scope_id="acct-42",
        model="deepseek-chat",
        provider_url="http://127.0.0.1:8000",
        provider_token="prov-tok",
        mcp_url="http://127.0.0.1:8001/mcp",
        mcp_token="mcp-tok",
        context_window=65536,
    )
    full_hash = hashlib.sha256(b"acct-42").hexdigest()

    t_new = transport.XiaoxTransport(cfg)
    assert t_new.runtime_dir == tmp_path / full_hash[:24]

    legacy_dir = tmp_path / full_hash
    legacy_dir.mkdir()
    t_legacy = transport.XiaoxTransport(cfg)
    assert t_legacy.runtime_dir == legacy_dir


def test_qualification_probe_skips_chmod_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(qualification, "os", types.SimpleNamespace(name="nt"))
    called: list[int] = []
    orig_chmod = Path.chmod

    def spy_chmod(self: Path, mode: int, *args, **kwargs):
        called.append(mode)
        return orig_chmod(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "chmod", spy_chmod)
    probe = qualification._Probe(tmp_path)
    probe.initialize()
    assert probe.database.exists()
    assert called == []
