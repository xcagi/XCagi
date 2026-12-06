from pathlib import Path

from tests.public_site_contract import market_contract_root

FHD_ROOT = Path(__file__).resolve().parents[1]
ADMIN_CONSOLE = FHD_ROOT / "admin-console" / "src"


def test_diagnostic_terminal_is_cli_only_in_admin_console() -> None:
    routes = (ADMIN_CONSOLE / "adminHostRoutes.ts").read_text(encoding="utf-8")
    navigation = (ADMIN_CONSOLE / "constants" / "adminOperatorNav.ts").read_text(encoding="utf-8")
    api = (ADMIN_CONSOLE / "api" / "xcmaxAdmin.ts").read_text(encoding="utf-8")
    routes_root = FHD_ROOT / "app" / "fastapi_routes"
    proxy = "\n".join(
        source.read_text(encoding="utf-8")
        for source in [
            routes_root / "xcmax_admin.py",
            *sorted((routes_root / "admin_control").glob("*.py")),
        ]
    )

    assert "diagnostic-terminal" not in routes
    assert "diagnostic-terminal" not in navigation
    assert "DiagnosticTerminal" not in api
    assert "diagnostic-terminal" not in proxy
    assert not (ADMIN_CONSOLE / "views" / "DiagnosticTerminalView.vue").exists()
    assert not (ADMIN_CONSOLE / "views" / "DiagnosticTerminalView.css").exists()


def test_diagnostic_terminal_is_cli_only_in_modstore() -> None:
    market = market_contract_root()
    router = (market / "market" / "src" / "router" / "index.ts").read_text(encoding="utf-8")
    app = (market / "market" / "src" / "App.vue").read_text(encoding="utf-8")
    sidebar = (
        market / "market" / "src" / "components" / "workbench" / "SidebarUserMenu.vue"
    ).read_text(encoding="utf-8")
    app_factory = (market / "modstore_server" / "api" / "app_factory.py").read_text(
        encoding="utf-8"
    )

    assert "ops-terminal" not in router
    assert "ops-terminal" not in app
    assert "ops-terminal" not in sidebar
    assert "admin_diagnostic_terminal_api" not in app_factory
    assert not (market / "market" / "src" / "views" / "AdminOpsTerminalView.vue").exists()
    assert not (market / "modstore_server" / "admin_diagnostic_terminal_api.py").exists()


def test_cli_entrypoint_and_service_remain_available() -> None:
    market = market_contract_root()
    assert (market / "scripts" / "xcmax_terminal.py").is_file()
    assert (market / "modstore_server" / "diagnostic_terminal_cli.py").is_file()
    assert (market / "modstore_server" / "diagnostic_terminal_service.py").is_file()
