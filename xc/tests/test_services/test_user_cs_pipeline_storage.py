"""Exercise customer pipeline persistence on disposable files and independent processes."""

import importlib.util
import json
import multiprocessing
import os
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.domain.shared_services import user_cs_pipeline as pipelines


@pytest.mark.parametrize(
    "raw", [b'{"market_user_id":73,"reconciliation":{"status":"matched"}', b"\xff\xfe", b"[]", b""]
)
def test_unreadable_record_survives_load_and_save(tmp_path, monkeypatch, raw):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    path = pipelines._pipeline_file(73)
    path.write_bytes(raw)
    with pytest.raises(OSError):
        pipelines.load_pipeline(73)
    assert path.read_bytes() == raw
    with pytest.raises(OSError):
        pipelines.save_pipeline({"market_user_id": 73, "stage": "idle"})
    assert path.read_bytes() == raw
    other = pipelines.load_pipeline(74)
    assert other["stage"] == "idle" and pipelines.load_pipeline(74) == other
    assert [
        doc["market_user_id"]
        for doc in pipelines.list_pipeline_client_summaries()
        if doc["market_user_id"] in {73, 74}
    ] == [74]


def test_legacy_record_without_id_is_readable_but_a_conflicting_record_is_preserved(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    path = pipelines._pipeline_file(51)
    path.write_text('{"stage":"quoted"}', encoding="utf-8")
    assert pipelines.load_pipeline(51)["market_user_id"] == 51
    assert pipelines.save_pipeline({"market_user_id": " 51 ", "stage": "quoted"})["stage"] == "quoted"
    for identity in (51.5, True):
        with pytest.raises(ValueError):
            pipelines.save_pipeline({"market_user_id": identity})
    for identity in ("invalid-record-id", None, False, 51.5, 76):
        raw = json.dumps({"market_user_id": identity, "stage": "quoted"}).encode()
        path.write_bytes(raw)
        with pytest.raises(OSError):
            pipelines.load_pipeline(51)
        assert path.read_bytes() == raw


@pytest.mark.skipif(os.name != "posix", reason="POSIX mode bits and unprivileged symlink creation")
def test_lost_link_and_existing_shared_read_permissions_survive(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    link = pipelines._pipeline_file(52)
    link.symlink_to(tmp_path / "unavailable-volume")
    with pytest.raises(OSError):
        pipelines.load_pipeline(52)
    assert link.is_symlink() and not link.exists()
    doc = pipelines.load_pipeline(53)
    path = pipelines._pipeline_file(53)
    path.chmod(0o640)
    pipelines.save_pipeline({**doc, "stage": "quoted"})
    assert path.stat().st_mode & 0o777 == 0o640


def test_failed_replace_keeps_original_and_removes_uncommitted_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    original = pipelines.load_pipeline(31)
    path = pipelines._pipeline_file(31)
    first = path.read_bytes()

    def fail(*args):
        raise OSError("isolated output unavailable")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        pipelines.save_pipeline({**original, "stage": "quoted"})
    assert path.read_bytes() == first and not list(path.parent.glob("*.tmp"))


def test_first_load_returns_the_committed_document(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    first = pipelines.load_pipeline(61)
    assert first == json.loads(pipelines._pipeline_file(61).read_text(encoding="utf-8"))
    assert first == pipelines.load_pipeline(61)


def _cold_reader(root, missing, release, result):
    os.environ["XCAGI_DATA_DIR"] = root
    read = pipelines._read_pipeline_file

    def paced(*args, **kwargs):
        doc = read(*args, **kwargs)
        if doc is None and not missing.is_set():
            missing.set()
            if not release.wait(10):
                raise RuntimeError("writer did not commit")
        return doc

    pipelines._read_pipeline_file = paced
    result.put(pipelines.load_pipeline(71))


def test_cold_read_does_not_replace_customer_committed_by_another_process(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    ctx = multiprocessing.get_context("spawn")
    missing, release, result = ctx.Event(), ctx.Event(), ctx.Queue()
    reader = ctx.Process(target=_cold_reader, args=(str(tmp_path), missing, release, result))
    reader.start()
    try:
        assert missing.wait(10)
        saved = pipelines.save_pipeline(
            {
                "market_user_id": 71,
                "stage": "reconciled",
                "reconciliation": {"id": "fixture"},
                "username": "",
                "timeline": [],
            }
        )
        release.set()
        reader.join(10)
        assert reader.exitcode == 0
        assert result.get(timeout=2) == saved
        assert json.loads(pipelines._pipeline_file(71).read_text(encoding="utf-8")) == saved
    finally:
        release.set()
        if reader.is_alive():
            reader.terminate()
        reader.join(10)
        result.close()


def _save_snapshots(root, writer, begin):
    os.environ["XCAGI_DATA_DIR"] = root
    if not begin.wait(10):
        raise RuntimeError("writers did not start")
    for version in range(12):
        accepted = pipelines.save_pipeline(
            {
                "market_user_id": 72,
                "writer": writer,
                "version": version,
                "description": writer * 16384,
            }
        )
        assert accepted["writer"] == writer
        current = pipelines.load_pipeline(72)
        assert current["description"] == current["writer"] * 16384


def test_two_processes_only_publish_complete_snapshots(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    ctx = multiprocessing.get_context("spawn")
    begin = ctx.Event()
    workers = [
        ctx.Process(target=_save_snapshots, args=(str(tmp_path), writer, begin))
        for writer in ("A", "B")
    ]
    for worker in workers:
        worker.start()
    try:
        begin.set()
        for worker in workers:
            worker.join(15)
            assert worker.exitcode == 0
        final = pipelines.load_pipeline(72)
        assert final["version"] == 11
        assert final["description"] == final["writer"] * 16384
        assert not list(pipelines._pipeline_file(72).parent.glob("*.tmp"))
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
            worker.join(10)


def test_registered_customer_read_reports_failure_and_preserves_existing_evidence(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    path = pipelines._pipeline_file(42)
    raw = b'{"stage":"reconciled","reconciliation":"owner-fixture"'
    path.write_bytes(raw)
    mod = "xcagi-customer-service-bridge"
    entry = (
        Path(__file__).resolve().parents[2] / "mods" / "bridge" / mod / "backend" / "blueprints.py"
    )
    spec = importlib.util.spec_from_file_location("customer_pipeline_storage_bridge", entry)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    app = FastAPI()
    module.register_fastapi_routes(app, mod)
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get(
            f"/api/mod/{mod}/user-cs/pipeline",
            params={"market_user_id": 42, "auto_advance": "false"},
        )
    assert response.status_code >= 500
    assert "owner-fixture" not in response.text and path.read_bytes() == raw
