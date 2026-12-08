"""Verify the two-user OA journey through a signed client asset and real HTTP."""

from pathlib import Path

from app.fastapi_routes.mod_runtime_frontend import router as runtime_router
from tests.test_deep_mods.runtime_browser import run_signed_workspace_in_chromium
from tests.test_deep_mods.test_oa_workspace import MOD
from tests.test_deep_mods.test_oa_workspace import office as office


def test_applicant_and_reviewer_in_chromium(office, tmp_path):
    office.app.include_router(runtime_router, prefix="/api/mods")
    run_signed_workspace_in_chromium(
        office.app, tmp_path, MOD, Path(__file__).with_name("oa_workspace_browser.cjs")
    )
