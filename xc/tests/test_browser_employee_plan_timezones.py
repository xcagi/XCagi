"""Original registration component, host auth and SQL; no employee tool is executed."""

import json
import os
import socket
import subprocess
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import uvicorn
from fastapi import FastAPI

from app.application.employee_runtime import scheduler
from app.db.models import UserPreference
from app.db.models.agent import AgentRunRecord
from app.fastapi_routes.xcmax_admin import router
from tests.application.test_employee_runtime_scheduler import _reset_scheduler as _reset_scheduler
from tests.application.test_employee_runtime_scheduler import canonical_cron as canonical_cron
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.browser_runtime import browser_executable as browser_executable
from tests.fixtures.browser_runtime import playwright_runtime as playwright_runtime

ROOT = Path(__file__).resolve().parents[1]
pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.getenv("XCAGI_PLAN_TIMEZONE_BROWSER") != "1",
        reason="Explicit native employee schedule browser acceptance",
    ),
]


def test_original_plan_confirmation_and_stale_request(
    canonical_cron, tmp_path, monkeypatch, browser_executable
):
    from playwright.sync_api import expect, sync_playwright

    case = canonical_cron
    evidence = Path(os.environ["XCAGI_PLAN_TIMEZONE_EVIDENCE"])
    evidence.mkdir(parents=True, exist_ok=True)
    template = scheduler._jobs["daily-orchestrator"]
    jobs = {}
    for key, zone in [("tokyo", "Asia/Tokyo"), ("new-york", "America/New_York")]:
        jobs[key] = replace(
            template,
            job_id=key,
            timezone=zone,
            timezone_explicit=True,
            hour=9,
            minute=0,
            next_run_at=scheduler._initial_scheduled_run(
                datetime.now(ZoneInfo(zone)) + timedelta(days=1), 9, 0
            ),
        )
    monkeypatch.setattr(scheduler, "_jobs", jobs)
    host = FastAPI()
    host.include_router(router)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    api = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(host, host="127.0.0.1", port=api, log_level="error", access_log=False)
    )
    thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started
    front = ROOT / "frontend"
    html = front / ".codex-plan-timezone-acceptance.html"
    assert not html.exists()
    html.write_text(
        """<!doctype html><html><meta charset="utf-8"><main id="app"></main><script type="module">import {createApp} from 'vue';import {createRouter,createWebHistory} from 'vue-router';import View from '/src/components/workflow/EmployeeScheduleRegistration.vue';createApp(View,{employeeId:'receipt-clerk'}).use(createRouter({history:createWebHistory(),routes:[{path:'/:pathMatch(.*)*',component:{template:'<div/>'}}]})).mount('#app');</script></html>"""
    )
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        web = reserve.getsockname()[1]
    env = {
        **os.environ,
        "VITE_DEV_PORT": str(web),
        "VITE_API_BASE": f"http://127.0.0.1:{api}",
        "VITE_XCAGI_PRODUCT_SKU": "enterprise",
    }
    log = (tmp_path / "vite.log").open("w")
    process = subprocess.Popen(
        [
            "node",
            "--require",
            "./vite-polyfill.cjs",
            "./node_modules/vite/bin/vite.js",
            "--host",
            "127.0.0.1",
            "--port",
            str(web),
            "--strictPort",
        ],
        cwd=front,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )

    def preferences():
        with case.actor.factory() as db:
            return {
                r.user_id: json.loads(r.preference_value) for r in db.query(UserPreference).all()
            }

    try:
        import urllib.request

        for _ in range(150):
            assert process.poll() is None
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{web}/" + html.name, timeout=0.2)
                break
            except OSError:
                time.sleep(0.1)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=browser_executable, headless=True, chromium_sandbox=True
            )
            context = browser.new_context(extra_http_headers=case.actor.headers)
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{web}/" + html.name)
            forms = page.locator("form")
            expect(forms).to_have_count(2)
            tokyo = page.locator("form").filter(has_text="（Asia/Tokyo）")
            ny = page.locator("form").filter(has_text="（America/New_York）")
            expect(tokyo).to_contain_text("09:00（Asia/Tokyo）")
            expect(ny).to_contain_text("09:00（America/New_York）")
            for i in range(2):
                forms.nth(i).get_by_role("button", name="启用登记", exact=True).click()
                expect(forms.nth(i)).to_contain_text("已生效")
            before = preferences()
            assert len(before) == 2
            assert {p["schedule_rule"] for p in before.values()} == {
                j.schedule_rule for j in jobs.values()
            }
            page.screenshot(path=str(evidence / "two-local-plans-confirmed.png"), full_page=True)
            jobs["tokyo"].hour = 10
            jobs["tokyo"].next_run_at = scheduler._initial_scheduled_run(
                datetime.now(ZoneInfo("Asia/Tokyo")) + timedelta(days=1), 10, 0
            )
            tokyo.get_by_role("button", name="保存有效期", exact=True).click()
            expect(page.get_by_role("alert")).to_contain_text("定时规则已变化")
            assert preferences() == before
            page.reload()
            expect(tokyo).to_contain_text("计划待重新确认")
            expect(tokyo).to_contain_text("10:00（Asia/Tokyo）")
            page.screenshot(path=str(evidence / "changed-plan-reconfirmation.png"), full_page=True)
            tokyo.get_by_role("button", name="启用登记", exact=True).click()
            expect(tokyo).to_contain_text("已生效")
            after = preferences()
            changed = [
                key for key in before if before[key]["generation"] != after[key]["generation"]
            ]
            assert len(changed) == 1
            assert after[changed[0]]["schedule_rule"] == jobs["tokyo"].schedule_rule
            assert all(after[key] == before[key] for key in before if key not in changed)
            with case.actor.factory() as db:
                assert db.query(AgentRunRecord).count() == 0
            assert not errors, errors
            (evidence / "employee-plan-timezone-native-browser.json").write_text(
                json.dumps(
                    {
                        "source_sha": subprocess.check_output(
                            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
                        ).strip(),
                        "candidate_dirty": True,
                        "real_host_session_sql_registration_and_original_vue": True,
                        "two_zones_displayed": True,
                        "stale_plan_rejected_without_writes": True,
                        "new_plan_explicitly_reconfirmed_with_new_generation": True,
                        "other_plan_unchanged": True,
                        "employee_runs_created": 0,
                        "chromium_sandbox": True,
                        "browser": browser.version,
                        "production_acceptance": False,
                        "page_errors": errors,
                    },
                    indent=2,
                )
            )
            context.close()
            browser.close()
    finally:
        process.terminate()
        process.wait(timeout=10)
        log.close()
        html.unlink(missing_ok=True)
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()
