from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest

from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor

REPO = Path(__file__).resolve().parents[1]
MOD_DIR = REPO / "mods" / "bridge" / "xcagi-planner-bridge"


def test_planner_mod_manifest_facade():
    from tests.mod_presence import skip_if_bridge_mod_absent

    skip_if_bridge_mod_absent("xcagi-planner-bridge")
    data = json.loads((MOD_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert data["id"] == "xcagi-planner-bridge"
    assert data.get("config", {}).get("planner_facade") is True


def test_planner_blueprints_exposes_chat_routes():
    from tests.mod_presence import skip_if_bridge_mod_absent

    skip_if_bridge_mod_absent("xcagi-planner-bridge")
    text = (MOD_DIR / "backend" / "blueprints.py").read_text(encoding="utf-8")
    assert "/chat/stream" in text
    assert "/intent/test" in text
    assert "/tools/registry" in text
    assert "/tools/execute" in text
    assert "app.mod_sdk.planner_compat" in text


def test_planner_chat_aliases_share_the_same_http_handlers():
    from fastapi import FastAPI

    from tests.mod_presence import skip_if_bridge_mod_absent

    skip_if_bridge_mod_absent("xcagi-planner-bridge")
    app = FastAPI()
    register = runpy.run_path(str(MOD_DIR / "backend" / "blueprints.py"))[
        "register_fastapi_routes"
    ]
    register(app, "xcagi-planner-bridge")
    prefix = "/api/mod/xcagi-planner-bridge"
    routes = {route.path: route for route in app.routes if "POST" in (route.methods or set())}
    for canonical, alias in (("/chat", "/unified_chat"), ("/chat/batch", "/unified_chat/batch")):
        assert routes[prefix + alias].endpoint is routes[prefix + canonical].endpoint
        assert routes[prefix + alias].deprecated is True


def test_mod_sdk_planner_compat_exports():
    from app.mod_sdk.planner_compat import PLANNER_FACADE_MOD_ID, chat, chat_batch, chat_stream

    assert PLANNER_FACADE_MOD_ID == "xcagi-planner-bridge"
    assert callable(chat) and callable(chat_batch) and callable(chat_stream)


def test_list_planner_tools_registry(trusted_actor):
    from app.mod_sdk.planner_compat import list_planner_tools_registry

    data = list_planner_tools_registry(trusted_actor(permissions=["customer.view"]).request)
    assert data.get("success") is True
    assert isinstance(data.get("tool_names"), list)
    assert len(data["tool_names"]) >= 1
    assert "execution_path" in data
    assert "delegate" in data


def test_planner_compat_service_importable():
    from app.application.ai_chat.compat.entry import (
        execute_compat_chat,
        execute_compat_chat_batch,
    )

    assert callable(execute_compat_chat)
    assert callable(execute_compat_chat_batch)
