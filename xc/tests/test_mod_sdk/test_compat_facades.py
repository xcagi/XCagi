"""mod_sdk compat 门面（neuro_bus / approval / lan / planner）mock 单测。"""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.requests import Request

from app.application import lan_app_service as lan_compat
from app.mod_sdk import approval_compat, neuro_bus_compat, planner_compat
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def _http_request() -> Request:
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "path": "/",
        "headers": [],
        "query_string": b"",
        "client": ("127.0.0.1", 12345),
    }
    return Request(scope)


class TestNeuroBusCompat:
    def test_list_facade_registry_shape(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("XCAGI_NEURO_BUS_VIA_MOD", raising=False)
        monkeypatch.delenv("XCAGI_DISABLE_NEURO_BUS_MOD", raising=False)
        with patch.object(neuro_bus_compat, "is_neuro_bus_via_mod_enabled", return_value=False):
            reg = neuro_bus_compat.list_neuro_bus_facade_registry()
        assert reg["success"] is True
        assert reg["mod_id"] == neuro_bus_compat.NEURO_BUS_BRIDGE_MOD_ID
        assert reg["endpoint_count"] == len(reg["endpoints"])
        assert "GET /neurobus/health" in reg["endpoints"]

    def test_via_mod_enabled_env_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XCAGI_NEURO_BUS_VIA_MOD", "1")
        assert neuro_bus_compat.is_neuro_bus_via_mod_enabled() is True

    def test_via_mod_disabled_env_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XCAGI_DISABLE_NEURO_BUS_MOD", "true")
        assert neuro_bus_compat.is_neuro_bus_via_mod_enabled() is False

    def test_is_mod_installed_from_manager(self, monkeypatch: pytest.MonkeyPatch) -> None:
        mm = MagicMock()
        mm.list_all_mods.return_value = [{"id": neuro_bus_compat.NEURO_BUS_BRIDGE_MOD_ID}]
        with (
            patch("app.infrastructure.mods.mod_manager.get_mod_manager", return_value=mm),
            patch("app.infrastructure.mods.mod_manager.is_mods_disabled", return_value=False),
        ):
            assert neuro_bus_compat.is_neuro_bus_mod_installed() is True


class TestApprovalCompat:
    def test_list_facade_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("XCAGI_APPROVAL_VIA_MOD", raising=False)
        with patch.object(approval_compat, "is_approval_via_mod_enabled", return_value=False):
            reg = approval_compat.list_approval_facade_registry()
        assert reg["facade_prefix"] == approval_compat.FACADE_PREFIX
        assert reg["execution_path"] == "host.api"
        assert "POST /requests" in reg["endpoints"]

    def test_approval_via_mod_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XCAGI_APPROVAL_VIA_MOD", "yes")
        assert approval_compat.is_approval_via_mod_enabled() is True


class TestLanCompat:
    def test_list_lan_facade_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("XCAGI_LAN_VIA_MOD", raising=False)
        with patch.object(lan_compat, "is_lan_via_mod_enabled", return_value=False):
            reg = lan_compat.list_lan_facade_registry()
        assert reg["phase"] == "J"
        assert "GET /lan/status" in reg["endpoints"]

    def test_lan_mod_installed_disk_fallback(self, tmp_path: Path) -> None:
        mod_dir = tmp_path / lan_compat.LAN_BRIDGE_MOD_ID
        mod_dir.mkdir()
        (mod_dir / "manifest.json").write_text(
            '{"id":"xcagi-lan-license-bridge"}', encoding="utf-8"
        )
        with (
            patch(
                "app.infrastructure.mods.mod_manager.get_mod_manager",
                side_effect=FileNotFoundError("mods root working directory unavailable"),
            ),
            patch.object(lan_compat, "_resolve_mod_dir", return_value=mod_dir),
        ):
            assert lan_compat.is_lan_mod_installed() is True


class TestPlannerCompat:
    @pytest.mark.asyncio
    async def test_chat_delegates_execute(self) -> None:
        req = _http_request()
        with patch(
            "app.fastapi_routes.domains.conversation.chat_routes.ai_chat_unified_compat",
            new_callable=AsyncMock,
            return_value={"success": True, "response": "ok"},
        ) as mock_exec:
            out = await planner_compat.chat(req, {"message": "你好"})
        mock_exec.assert_awaited_once()
        assert out["success"] is True

    @pytest.mark.asyncio
    async def test_stream_preserves_host_response_and_request(self) -> None:
        from fastapi.responses import JSONResponse

        req = _http_request()
        response = JSONResponse({"code": "REPLAY_UNAVAILABLE"}, status_code=503)
        with patch(
            "app.fastapi_routes.domains.conversation.chat_routes.ai_unified_chat_stream",
            new_callable=AsyncMock,
            return_value=response,
        ) as host:
            result = await planner_compat.chat_stream(req, {"message": "查询市场"})
        assert result is response
        host.assert_awaited_once()
        assert host.call_args.args[0] is req
        assert host.call_args.args[1].message == "查询市场"

    @pytest.mark.asyncio
    async def test_batch_delegates_host(self) -> None:
        req = _http_request()
        with patch(
            "app.fastapi_routes.domains.conversation.chat_routes.ai_chat_batch_compat",
            new_callable=AsyncMock,
            return_value={"success": True},
        ) as host:
            assert (await planner_compat.chat_batch(req, {"messages": ["查询市场"]}))["success"]
        host.assert_awaited_once()
        assert host.call_args.args[0] is req

    def test_intent_test_empty_message(self) -> None:
        out = planner_compat.intent_test({"message": "  "})
        assert out.status_code == 400

    def test_intent_test_success(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "app.domain.app_pure.ai_chat_helpers.recognize_intents",
            lambda msg: [{"intent": "greeting", "confidence": 0.9}],
        )
        out = planner_compat.intent_test({"message": "你好"})
        assert out["success"] is True
        assert out["data"][0]["intent"] == "greeting"

    def test_list_planner_tools_registry(
        self, monkeypatch: pytest.MonkeyPatch, trusted_actor
    ) -> None:
        actor = trusted_actor(permissions=["customer.view"])
        received = []
        monkeypatch.setattr(
            "app.mod_sdk.planner_tools.list_planner_tools_registry_detail",
            lambda context: received.append(context) or {"tools": ["price_list"]},
        )
        reg = planner_compat.list_planner_tools_registry(actor.request)
        assert reg["tools"] == ["price_list"]
        assert received[0]["_actor_authorization"] == actor.context["_actor_authorization"]

    def test_retired_raw_chat_exports_are_not_available_to_mods(self) -> None:
        for name in (
            "execute_compat_chat",
            "execute_compat_chat_batch",
            "compat_chat_stream_async",
            "resolve_ai_tier_for_request",
        ):
            assert not hasattr(planner_compat, name)


class TestCanonicalServiceExports:
    def test_legacy_getters_share_bootstrap_authority(self, monkeypatch):
        from app import bootstrap, services
        from app.application.facades import excel_facade
        from app.application.product_import_app_service import ProductImportApplicationService
        from app.di.registry import ServiceContainer

        container = ServiceContainer()
        container._materials_service = object()
        container._products_service = object()
        container._extract_log_service = object()
        container._product_import_service = object()
        monkeypatch.setattr(bootstrap, "get_service_registry", lambda: container)

        for name in (
            "get_ai_product_parser",
            "get_materials_service",
            "get_products_service",
            "get_extract_log_service",
            "get_product_import_service",
        ):
            assert getattr(services, name) is getattr(bootstrap, name)
        assert excel_facade.get_product_import_service is bootstrap.get_product_import_service
        assert excel_facade.get_product_import_service() is container._product_import_service
        assert ProductImportApplicationService()._product_import_service is (
            container._product_import_service
        )
        assert excel_facade.get_ai_product_parser is bootstrap.get_ai_product_parser
        assert isinstance(excel_facade.get_ai_product_parser(), services.AIProductParser)

    @pytest.mark.parametrize("name", ["excel", "session", "template", "tts"])
    def test_domain_facades_do_not_import_legacy_service_aggregator(self, name):
        path = Path(__file__).resolve().parents[2] / "app" / "application" / "facades"
        tree = ast.parse((path / f"{name}_facade.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("app.services")
                if node.module == "app":
                    assert all(alias.name != "services" for alias in node.names)
            elif isinstance(node, ast.Import):
                assert all(not alias.name.startswith("app.services") for alias in node.names)

@pytest.mark.parametrize(
    ("module_name", "function_name", "args", "disable_key", "enable_key"),
    [
        ("approval_compat", "is_approval_via_mod_enabled", (),
         "XCAGI_DISABLE_APPROVAL_MOD", "XCAGI_APPROVAL_VIA_MOD"),
        ("model_payment_compat", "is_model_payment_via_mod_enabled", (),
         "XCAGI_DISABLE_MODEL_PAYMENT_MOD", "XCAGI_MODEL_PAYMENT_VIA_MOD"),
        ("planner_pages_compat", "is_planner_pages_via_mod_enabled", (),
         "XCAGI_DISABLE_PLANNER_PAGES_MOD", "XCAGI_PLANNER_PAGES_VIA_MOD"),
        ("mod_views_compat", "is_mod_views_physical_enabled", ("xcagi-planner-bridge",),
         "XCAGI_DISABLE_MOD_PHYSICAL_VIEWS", "XCAGI_MOD_PHYSICAL_VIEWS"),
    ],
)
@pytest.mark.parametrize("raw,disabled", [(None, False), ("", False), ("  ", False),
    ("0", False), ("false", False), ("1", True), (" TRUE ", True),
    ("YeS", True), ("on", True)])
def test_mod_facade_env_disable_precedence(
    monkeypatch, module_name, function_name, args, disable_key, enable_key, raw, disabled
):
    import importlib

    from app.utils.deployment import env_flag

    module = importlib.import_module(f"app.mod_sdk.{module_name}")
    assert module.env_flag is env_flag
    monkeypatch.setenv(enable_key, " yes ")
    if raw is None:
        monkeypatch.delenv(disable_key, raising=False)
    else:
        monkeypatch.setenv(disable_key, raw)
    assert getattr(module, function_name)(*args) is (not disabled)


def test_lan_manifest_fallback_uses_existing_source_locator(tmp_path, monkeypatch):
    from app.mod_sdk import mod_source_paths

    monkeypatch.setattr(
        mod_source_paths, "__file__", str(tmp_path / "app/mod_sdk/mod_source_paths.py")
    )
    monkeypatch.setattr(
        "app.infrastructure.mods.mod_manager.get_mod_manager",
        MagicMock(side_effect=FileNotFoundError("no installed registry")),
    )
    monkeypatch.delenv("XCAGI_DISABLE_LAN_MOD", raising=False)
    monkeypatch.delenv("XCAGI_LAN_VIA_MOD", raising=False)
    for relative in ("bridge", ""):
        mod_dir = tmp_path / "mods" / relative / lan_compat.LAN_BRIDGE_MOD_ID
        mod_dir.mkdir(parents=True)
        manifest = mod_dir / "manifest.json"
        manifest.write_text('{"config":{"lan_facade":true}}', encoding="utf-8")
        assert lan_compat._resolve_mod_dir() == mod_dir
        assert lan_compat.is_lan_via_mod_enabled() is True
        manifest.unlink()
    assert lan_compat._resolve_mod_dir() is None
    assert lan_compat.is_lan_via_mod_enabled() is False


def test_source_locator_keeps_live_precedence_and_source_symlink(tmp_path, monkeypatch):
    from app.mod_sdk import mod_source_paths

    roots = [tmp_path / name for name in ("first", "second")]
    for root in roots:
        source = root / "app/mod_sdk/mod_source_paths.py"
        source.parent.mkdir(parents=True)
        source.touch()
        layered = root / "mods/bridge/native-path-fixture"
        layered.mkdir(parents=True)
        (layered / "manifest.json").write_text("{}")
    link = tmp_path / "active-source.py"
    link.symlink_to(roots[0] / "app/mod_sdk/mod_source_paths.py")
    monkeypatch.setattr(mod_source_paths, "__file__", str(link))
    assert mod_source_paths.mod_source_dir("native-path-fixture") == (
        roots[0] / "mods/bridge/native-path-fixture"
    )
    direct = roots[0] / "mods/native-path-fixture"
    direct.mkdir()
    manifest = direct / "manifest.json"
    manifest.write_text("{}")
    assert mod_source_paths.mod_source_dir("native-path-fixture") == direct
    manifest.unlink()
    assert mod_source_paths.mod_source_dir("native-path-fixture") != direct
    link.unlink()
    link.symlink_to(roots[1] / "app/mod_sdk/mod_source_paths.py")
    assert mod_source_paths.mod_source_dir("native-path-fixture") == (
        roots[1] / "mods/bridge/native-path-fixture"
    )
    (roots[1] / "mods/bridge/native-path-fixture/manifest.json").unlink()
    assert mod_source_paths.mod_source_dir("native-path-fixture") is None
    assert mod_source_paths.mod_source_dir("native-path-fixture", repo_root=roots[0]) == (
        roots[0] / "mods/bridge/native-path-fixture"
    )


@pytest.mark.parametrize(
    ("module_name", "mod_id"),
    [
        ("app.mod_sdk.approval_compat", "xcagi-approval-bridge"),
        ("app.mod_sdk.model_payment_compat", "xcagi-model-payment-bridge"),
        ("app.mod_sdk.planner_pages_compat", "xcagi-planner-bridge"),
        ("app.application.lan_app_service", "xcagi-lan-license-bridge"),
    ],
)
@pytest.mark.parametrize(
    "case",
    [
        "registered",
        "missing_manifest",
        "empty_path",
        "missing_meta",
        "io_error",
        "type_error",
        "source_missing",
        "source_error",
    ],
)
def test_registered_bridge_directory_contract(tmp_path, monkeypatch, module_name, mod_id, case):
    from importlib import import_module
    from types import SimpleNamespace

    from app.mod_sdk import mod_source_paths

    module = import_module(module_name)
    installed = tmp_path / "installed"
    installed.mkdir()
    source = tmp_path / "source"
    source.mkdir()
    (source / "manifest.json").write_text("{}", encoding="utf-8")
    if case == "registered":
        (installed / "manifest.json").write_text("{}", encoding="utf-8")
    manager = MagicMock()
    manager.get_mod.return_value = (
        None
        if case == "missing_meta"
        else SimpleNamespace(mod_path="" if case == "empty_path" else str(installed))
    )
    if case == "io_error":
        manager.get_mod.side_effect = OSError("lookup unavailable")
    if case == "type_error":
        manager.get_mod.side_effect = TypeError("programming error")
    source_lookup = MagicMock(return_value=None if case == "source_missing" else source)
    if case == "source_error":
        source_lookup.side_effect = OSError("source unavailable")
    monkeypatch.setattr(mod_source_paths, "mod_source_dir", source_lookup)
    with patch("app.infrastructure.mods.mod_manager.get_mod_manager", return_value=manager):
        if case in ("type_error", "source_error"):
            with pytest.raises(TypeError if case == "type_error" else OSError):
                module._resolve_mod_dir()
        else:
            expected = (
                installed if case == "registered" else None if case == "source_missing" else source
            )
            assert module._resolve_mod_dir() == expected
    manager.get_mod.assert_called_once_with(mod_id)
    manager.resolve_mod_directory.assert_not_called()
    if case in ("registered", "type_error"):
        source_lookup.assert_not_called()
    else:
        source_lookup.assert_called_once_with(mod_id)


@pytest.mark.parametrize(
    "module_name",
    [
        "app.mod_sdk.approval_compat",
        "app.mod_sdk.model_payment_compat",
        "app.mod_sdk.neuro_bus_compat",
        "app.mod_sdk.erp_domain_compat",
        "app.application.lan_app_service",
    ],
)
@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (b'{"config":{"enabled":true}}', {"config": {"enabled": True}}),
        (b"{}", {}),
        (b"[]", {}),
        (b"null", {}),
        (b"false", {}),
        (b'"string"', {}),
        (b"{", {}),
        (b"\xff", {}),
        (None, {}),
    ],
)
def test_bridge_manifest_read_contract(tmp_path, monkeypatch, module_name, payload, expected):
    from importlib import import_module

    module = import_module(module_name)
    calls = []

    def resolve():
        calls.append(module_name)
        return tmp_path

    monkeypatch.setattr(module, "_resolve_mod_dir", resolve)
    manifest = tmp_path / "manifest.json"
    if payload is not None:
        manifest.write_bytes(payload)
    assert module._read_manifest() == expected
    assert calls == [module_name]
    if payload is not None:
        assert manifest.read_bytes() == payload


@pytest.mark.parametrize(
    "module_name",
    [
        "app.mod_sdk.approval_compat",
        "app.mod_sdk.model_payment_compat",
        "app.mod_sdk.neuro_bus_compat",
        "app.mod_sdk.erp_domain_compat",
        "app.application.lan_app_service",
    ],
)
@pytest.mark.parametrize("error", [None, OSError, RuntimeError, TypeError])
def test_bridge_manifest_preserves_resolver_boundary(monkeypatch, module_name, error):
    from importlib import import_module

    module = import_module(module_name)

    def resolve():
        if error is not None:
            raise error("resolver failed")
        return None

    monkeypatch.setattr(module, "_resolve_mod_dir", resolve)
    if error is None:
        assert module._read_manifest() == {}
    else:
        with pytest.raises(error, match="resolver failed"):
            module._read_manifest()


def test_bridge_manifest_is_not_cached(tmp_path):
    from app.mod_sdk.mod_source_paths import read_bridge_manifest

    first = read_bridge_manifest(tmp_path)
    first["changed"] = True
    assert read_bridge_manifest(tmp_path) == {}
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"v":1}', encoding="utf-8")
    first = read_bridge_manifest(tmp_path)
    first["v"] = 99
    manifest.write_text('{"v":2}', encoding="utf-8")
    assert read_bridge_manifest(tmp_path) == {"v": 2}


@pytest.mark.parametrize(
    ("module_name", "stem", "mod_id"),
    [
        ("app.mod_sdk.approval_compat", "approval", "xcagi-approval-bridge"),
        ("app.mod_sdk.model_payment_compat", "model_payment", "xcagi-model-payment-bridge"),
        ("app.mod_sdk.erp_domain_compat", "erp_domain", "xcagi-erp-domain-bridge"),
        ("app.application.lan_app_service", "lan", "xcagi-lan-license-bridge"),
    ],
)
@pytest.mark.parametrize(
    ("case", "expected", "calls"),
    [
        ("disabled", False, ["disabled"]),
        ("hit", True, ["disabled", "manager", "list"]),
        ("trimmed_hit", True, ["disabled", "manager", "list"]),
        ("miss_present", True, ["disabled", "manager", "list", "resolve"]),
        ("miss_absent", False, ["disabled", "manager", "list", "resolve"]),
        ("disabled_io", True, ["disabled", "resolve"]),
        ("manager_io", True, ["disabled", "manager", "resolve"]),
        ("list_io", True, ["disabled", "manager", "list", "resolve"]),
        ("bad_row", AttributeError, ["disabled", "manager", "list"]),
        ("manager_type", TypeError, ["disabled", "manager"]),
        ("resolver_io", OSError, ["disabled", "manager", "list", "resolve"]),
        ("resolver_type", TypeError, ["disabled", "manager", "list", "resolve"]),
        ("empty_id", True, ["disabled", "manager", "list", "resolve"]),
        ("hit_then_bad_row", True, ["disabled", "manager", "list"]),
    ],
)
def test_bridge_installed_preserves_probe_order(
    monkeypatch, tmp_path, module_name, stem, mod_id, case, expected, calls
):
    from importlib import import_module

    module = import_module(module_name)
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    events = []
    manager = MagicMock()

    def disabled():
        events.append("disabled")
        if case == "disabled_io":
            raise OSError("disabled")
        return case == "disabled"

    def get_manager():
        events.append("manager")
        if case == "manager_io":
            raise OSError("manager")
        if case == "manager_type":
            raise TypeError("manager")
        return manager

    def list_mods():
        events.append("list")
        if case == "list_io":
            raise OSError("list")
        return {
            "hit": [{"id": mod_id}],
            "trimmed_hit": [{"id": f" {mod_id} "}],
            "bad_row": [None],
            "hit_then_bad_row": [{"id": mod_id}, None],
            "empty_id": [{"id": None}, {}],
        }.get(case, [{"id": "other"}])

    def resolve():
        events.append("resolve")
        if case == "resolver_io":
            raise OSError("resolver")
        if case == "resolver_type":
            raise TypeError("resolver")
        return None if case == "miss_absent" else tmp_path

    manager.list_all_mods.side_effect = list_mods
    monkeypatch.setattr("app.infrastructure.mods.mod_manager.is_mods_disabled", disabled)
    monkeypatch.setattr("app.infrastructure.mods.mod_manager.get_mod_manager", get_manager)
    monkeypatch.setattr(module, "_resolve_mod_dir", resolve)
    probe = getattr(module, f"is_{stem}_mod_installed")
    if isinstance(expected, type):
        with pytest.raises(expected):
            probe()
    else:
        assert probe() is expected
    assert events == calls
    assert manifest.read_text(encoding="utf-8") == "{}"

_PAGE_FLAG_CASES = [
    ("mod_views_compat", "is_mod_views_physical_enabled", ("xcagi-planner-bridge",),
     "views_physical", "XCAGI_DISABLE_MOD_PHYSICAL_VIEWS", "XCAGI_MOD_PHYSICAL_VIEWS"),
    ("mod_views_compat", "is_mod_views_physical_enabled", ("unknown-mod",),
     "views_physical", "XCAGI_DISABLE_MOD_PHYSICAL_VIEWS", "XCAGI_MOD_PHYSICAL_VIEWS"),
    ("planner_pages_compat", "is_planner_pages_via_mod_enabled", (),
     "planner_pages_via_mod", "XCAGI_DISABLE_PLANNER_PAGES_MOD", "XCAGI_PLANNER_PAGES_VIA_MOD"),
    ("customer_service_pages_compat", "is_customer_service_pages_via_mod_enabled", (),
     "customer_service_pages_via_mod", "XCAGI_DISABLE_CUSTOMER_SERVICE_PAGES_MOD",
     "XCAGI_CUSTOMER_SERVICE_PAGES_VIA_MOD"),
]


@pytest.mark.parametrize("module_name,fn,args,key,disable,enable", _PAGE_FLAG_CASES)
@pytest.mark.parametrize(
    "raw,expected",
    [
        (b'{"config":{"FLAG":true}}', True),
        (b'{"config":{"FLAG":false}}', False),
        (b'{"config":{"FLAG":1}}', False),
        (b'{"config":{"FLAG":"true"}}', False),
        (b'{"config":{"FLAG":null}}', False),
        (b'{"config":{"FLAG":[]}}', False),
        (b'{"config":{"FLAG":{}}}', False),
        (b"{}", False),
        (b"{", False),
        (b"\xff", False),
        (None, False),
        (b"[]", AttributeError),
        (b"null", AttributeError),
        (b'"x"', AttributeError),
        (b'{"config":[1]}', False),
        (b'{"config":1}', False),
        (b'{"config":null}', False),
    ],
)
def test_page_manifest_flag_contract(
    monkeypatch, tmp_path, module_name, fn, args, key, disable, enable, raw, expected
):
    from importlib import import_module

    module = import_module(f"app.mod_sdk.{module_name}")
    monkeypatch.delenv(disable, raising=False)
    monkeypatch.delenv(enable, raising=False)
    calls = []

    def resolve(*values):
        calls.append(values)
        return tmp_path

    monkeypatch.setattr(module, "_resolve_mod_dir", resolve)
    manifest = tmp_path / "manifest.json"
    if raw is not None:
        raw = raw.replace(b"FLAG", key.encode())
        manifest.write_bytes(raw)
    probe = getattr(module, fn)
    if isinstance(expected, type):
        with pytest.raises(expected):
            probe(*args)
    else:
        assert probe(*args) is expected
    assert calls == [args]
    if raw is not None:
        assert manifest.read_bytes() == raw
    else:
        assert not manifest.exists()
    for value in (True, False):
        manifest.write_text(
            '{"config":{"' + key + '":' + str(value).lower() + "}}", encoding="utf-8"
        )
        assert probe(*args) is value


@pytest.mark.parametrize("module_name,fn,args,key,disable,enable", _PAGE_FLAG_CASES)
@pytest.mark.parametrize("error", [None, OSError, TypeError, RuntimeError])
def test_page_manifest_resolver_boundary(
    monkeypatch, module_name, fn, args, key, disable, enable, error
):
    from importlib import import_module

    module = import_module(f"app.mod_sdk.{module_name}")
    monkeypatch.delenv(disable, raising=False)
    monkeypatch.delenv(enable, raising=False)

    def resolve(*values):
        if error is not None:
            raise error("resolver failed")
        return None

    monkeypatch.setattr(module, "_resolve_mod_dir", resolve)
    probe = getattr(module, fn)
    if error is None:
        assert probe(*args) is False
    else:
        with pytest.raises(error, match="resolver failed"):
            probe(*args)
    monkeypatch.setenv(enable, " YES ")
    assert probe(*args) is (args != ("unknown-mod",))
    monkeypatch.setenv(disable, "on")
    assert probe(*args) is False

