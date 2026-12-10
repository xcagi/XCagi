"""Mod rewrite and readiness are distinct durable workbench receipts."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize(
    "readiness,missing_user,raises,expected",
    [
        ({"ok": False, "gaps": ["manifest 无效"]}, False, False, "error"),
        ({"ok": False, "gaps": ["员工未登记"]}, False, False, "error"),
        ({}, False, False, "error"),
        ({"ok": 1}, False, False, "error"),
        (None, False, False, "error"),
        (None, True, False, "error"),
        (None, False, True, "error"),
        ({"ok": True}, False, False, "done"),
    ],
)
def test_mod_readiness_receipt(tmp_path, monkeypatch, readiness, missing_user, raises, expected):
    from modstore_server import agent_butler_orchestrate as butler
    from modstore_server import mod_scaffold_runner as scaffold
    from modstore_server import mod_snapshots, models
    from modstore_server import workbench_api as wa
    from modstore_server.infrastructure import library_paths
    from modstore_server.workbench.sessions import SessionStore

    sid = "a" * 24
    mod_dir = tmp_path / "mod"
    mod_dir.mkdir()
    target = mod_dir / "manifest.json"
    target.write_text("before", encoding="utf-8")
    data = {
        sid: {
            "id": sid,
            "user_id": 1,
            "intent": "butler",
            "status": "running",
            "steps": butler._butler_orchestrate_steps(),
            "artifact": None,
        }
    }
    store = SessionStore(data, asyncio.Lock(), lambda key: tmp_path / f"{key}.json")
    monkeypatch.setattr(wa, "_session_store", lambda: store)
    monkeypatch.setattr(wa, "_record_craft_step_skip_metric", lambda *_: None)
    monkeypatch.setattr(library_paths, "mod_dir", lambda _: mod_dir)
    monkeypatch.setattr(
        mod_snapshots, "capture_manifest_snapshot", lambda *_: {"snap_id": "original-snap"}
    )

    calls = []

    class Db:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def query(self, *_):
            return self

        def filter(self, *_):
            return self

        def first(self):
            calls.append("user")
            if missing_user and len(calls) == 2:
                return None
            return SimpleNamespace(id=1)

    async def resolve(*_):
        return "provider", "model", None

    def analyze(*_):
        if raises:
            raise OSError("readiness IO")
        return readiness

    writes = []

    def edit(**_):
        writes.append(True)
        target.write_text("after", encoding="utf-8")
        return {"ok": True, "apply": {"applied": True}}

    monkeypatch.setattr(models, "get_session_factory", lambda: Db)
    monkeypatch.setattr(scaffold, "resolve_llm_provider_model_auto", resolve)
    monkeypatch.setattr(scaffold, "analyze_mod_employee_readiness", analyze)
    monkeypatch.setattr(butler, "_do_vibe_edit", edit)

    async def run():
        await butler._pipeline_mod(
            sid, 1, "mod", "brief", "auto", ["manifest.json"], True, None, None
        )
        if expected == "error":
            await wa._finalize_session_done(sid, {"should_not_replace": True})

    asyncio.run(run())
    reopened = SessionStore({}, asyncio.Lock(), store.path_for)
    reopened.hydrate(sid)
    receipt = reopened.data[sid]
    steps = {step["id"]: step["status"] for step in receipt["steps"]}
    assert receipt["status"] == expected
    assert steps["vibe"] == "done"
    assert steps["validate"] == expected
    assert steps["complete"] == ("pending" if expected == "error" else "skipped")
    assert receipt["artifact"]["snapshot"] == {"snap_id": "original-snap"}
    assert receipt["artifact"]["vibe"]["apply"]["applied"] is True
    assert (receipt["artifact"]["readiness"].get("ok") is True) == (expected == "done")
    assert writes == [True]
    assert target.read_text(encoding="utf-8") == "after"


@pytest.mark.parametrize("terminal", ["error", "done"])
def test_failure_artifact_does_not_replace_terminal_receipt(tmp_path, terminal):
    from modstore_server.workbench.sessions import SessionProgress, SessionStore

    async def run():
        sid = "b" * 24
        data = {
            sid: {
                "id": sid,
                "user_id": 1,
                "status": terminal,
                "steps": [],
                "artifact": {"original": terminal},
            }
        }
        store = SessionStore(data, asyncio.Lock(), lambda key: tmp_path / f"{key}.json")
        store.persist(sid, required=True)
        progress = SessionProgress(store, lambda *_: None)
        await progress.fail(sid, "validate", "late", artifact={"late": True})
        assert store.load(sid)["status"] == terminal
        assert store.load(sid)["artifact"] == {"original": terminal}

    asyncio.run(run())
