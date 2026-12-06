"""Exercise customer pipeline persistence on disposable files and independent processes."""

import importlib.util
import json
import multiprocessing
import os
import time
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
    assert (
        pipelines.save_pipeline({"market_user_id": " 51 ", "stage": "quoted"})["stage"] == "quoted"
    )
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


def _pause_after_staging(root, uid, seq, ready):
    os.environ["XCAGI_DATA_DIR"] = root
    replace = os.replace

    def pause(source, destination):
        if Path(destination).name == f"{uid}.json":
            ready.set()
            time.sleep(30)
            raise RuntimeError("writer was not terminated at the publication barrier")
        return replace(source, destination)

    os.replace = pause
    pipelines.save_pipeline({"market_user_id": uid, "stage": "quoted", "sequence": seq})


def _kill_staged_writer(root, uid, seq):
    ctx = multiprocessing.get_context("spawn")
    ready = ctx.Event()
    worker = ctx.Process(target=_pause_after_staging, args=(str(root), uid, seq, ready))
    worker.start()
    try:
        assert ready.wait(15)
        worker.kill()
        worker.join(10)
        assert worker.exitcode is not None and worker.exitcode != 0
    finally:
        if worker.is_alive():
            worker.kill()
        worker.join(10)


def test_stopped_writes_leave_at_most_one_staging_file_and_keep_the_original(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    original = pipelines.load_pipeline(81)
    primary = pipelines._pipeline_file(81)
    before = primary.read_bytes()
    for seq in range(3):
        _kill_staged_writer(tmp_path, 81, seq)
        assert primary.read_bytes() == before
        remnants = list(primary.parent.glob(f"{primary.name}.*.tmp"))
        assert len(remnants) == 1
        assert json.loads(remnants[0].read_bytes())["sequence"] == seq
    saved = pipelines.save_pipeline({**original, "sequence": 7})
    assert json.loads(primary.read_bytes()) == saved
    assert not list(primary.parent.glob(f"{primary.name}.*.tmp"))


def test_first_interrupted_write_preserves_the_only_record_for_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    primary = pipelines._pipeline_file(82)
    _kill_staged_writer(tmp_path, 82, 4)
    remnants = list(primary.parent.glob(f"{primary.name}.*.tmp"))
    assert len(remnants) == 1 and not primary.exists()
    recoverable = remnants[0].read_bytes()
    assert json.loads(recoverable)["sequence"] == 4
    with pytest.raises(pipelines.PipelineStorageError):
        pipelines.load_pipeline(82)
    with pytest.raises(pipelines.PipelineStorageError):
        pipelines.save_pipeline({"market_user_id": 82, "sequence": 5})
    assert not primary.exists() and remnants[0].read_bytes() == recoverable
    assert pipelines.load_pipeline(83)["stage"] == "idle"


def test_legacy_uuid_files_are_reclaimed_only_with_a_valid_matching_primary(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    primary = pipelines._pipeline_file(84)
    legacy = primary.with_name(primary.name + "." + "a" * 32 + ".tmp")
    legacy.write_text('{"market_user_id":84,"sequence":9}')
    unrelated = primary.with_name(primary.name + ".operator-note.tmp")
    unrelated.write_text("keep")
    other = primary.with_name("85.json." + "b" * 32 + ".tmp")
    other.write_text("keep this original")
    with pytest.raises(pipelines.PipelineStorageError):
        pipelines.load_pipeline(84)
    primary.write_bytes(b'{"market_user_id":85}')
    with pytest.raises(pipelines.PipelineStorageError):
        pipelines.save_pipeline({"market_user_id": 84})
    assert json.loads(legacy.read_bytes())["sequence"] == 9
    primary.write_bytes(legacy.read_bytes())
    stored = pipelines.save_pipeline({"market_user_id": 84, "sequence": 10})
    assert json.loads(primary.read_bytes()) == stored and not legacy.exists()
    assert unrelated.read_text() == "keep" and other.read_text() == "keep this original"


@pytest.mark.skipif(os.name != "posix", reason="unprivileged temporary symlink creation")
def test_abandoned_slot_never_follows_a_link_to_another_record(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    original = pipelines.load_pipeline(86)
    primary = pipelines._pipeline_file(86)
    other = pipelines._pipeline_file(87)
    other.write_text('{"market_user_id":87,"sequence":12}')
    legacy_link = primary.with_name(primary.name + "." + "c" * 32 + ".tmp")
    legacy_link.symlink_to(other)
    fixed_slot = primary.with_name(primary.name + ".pending.tmp")
    fixed_slot.symlink_to(other)
    with pytest.raises(pipelines.PipelineStorageError):
        pipelines.save_pipeline({**original, "sequence": 8})
    assert pipelines.load_pipeline(86) == original
    assert fixed_slot.is_symlink() and legacy_link.is_symlink()
    assert json.loads(other.read_bytes())["sequence"] == 12
