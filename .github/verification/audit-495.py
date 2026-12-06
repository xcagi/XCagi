"""Exercise the pinned production audit API on temporary POSIX files only."""
import hashlib
import json
import multiprocessing
import os
import sqlite3
import sys
import tempfile
import time
import zipfile
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch


def digest(data):
    return hashlib.sha256(data).hexdigest()


def record(i, owner, size=800):
    return dict(action_id=f"audit-probe-{owner}-{i}", action="read_fixture", source="test",
                event_type="decision", risk_level="LOW", decision="approved", approver="fixture",
                outcome="recorded", policy="test", metadata={"owner":owner,"i":i,"checked":[True, None],
                "text":"原文 " + "a" * size})


def worker(mode, index, directory, barrier, queue):
    from app.domain.autonomy import audit_log as log
    barrier.wait(timeout=60)
    if mode == "restore":
        results = [log.reconcile_autonomy_audit_mirror() for _ in range(3)]
    else:
        if mode == "fault":
            os.environ["XCAGI_AUTONOMY_AUDIT_LOG_PATH"] = directory
        results = []
        for i in range(17 if mode == "fault" else 32):
            receipt = log.append_autonomy_audit(record(i, f"{mode}-{index}"))
            assert receipt["mirror_persisted"] is (mode != "fault")
            results.append(receipt["id"])
    queue.put((mode, os.getpid(), results))


def concurrently(modes, directory):
    ctx = multiprocessing.get_context("spawn")
    barrier, queue = ctx.Barrier(len(modes)), ctx.Queue()
    children = [ctx.Process(target=worker, args=(m,i,directory,barrier,queue))
                for i,m in enumerate(modes)]
    for child in children: child.start()
    try:
        output = [queue.get(timeout=90) for _ in children]
        for child in children:
            child.join(20)
            assert child.exitcode == 0
        return output
    finally:
        for child in children:
            if child.is_alive(): child.terminate()
            child.join()
        queue.close()


def compare(log):
    with closing(sqlite3.connect(log._db_path())) as db:
        db.row_factory = sqlite3.Row
        rows = {}
        for raw in db.execute("SELECT * FROM autonomy_audit_log ORDER BY id"):
            row = dict(raw)
            row["metadata"] = json.loads(row.pop("metadata_json"))
            rows[row["id"]] = row
    wire = log._jsonl_path().read_bytes()
    items = [json.loads(line) for line in wire.splitlines()]
    assert wire.endswith(b"\n") and len(items) == len(rows)
    assert {r["id"] for r in items} == set(rows)
    for r in items:
        assert r == rows[r["id"]]
    ordered = b"".join(json.dumps(r,ensure_ascii=False,sort_keys=True,
                      separators=(",",":")).encode()+b"\n" for r in rows.values())
    mirrored = b"".join(json.dumps(r,ensure_ascii=False,sort_keys=True,
                       separators=(",",":")).encode()+b"\n" for r in sorted(items,key=lambda r:r["id"]))
    assert digest(ordered) == digest(mirrored)
    return {"rows":len(items),"original_jsonl_bytes":len(wire),"original_jsonl_sha256":digest(wire),
            "normalized_sql_and_jsonl_sha256":digest(ordered)}


def measured_append(log, number):
    sql, reads, writes = [], [], []
    orig_connect, orig_open = sqlite3.connect, Path.open
    class Tracked:
        def __init__(self, inner): self.inner=inner
        def __getattr__(self,key): return getattr(self.inner,key)
        def __enter__(self): self.inner.__enter__(); return self
        def __exit__(self,*args): return self.inner.__exit__(*args)
        def read(self,*args):
            result=self.inner.read(*args);reads.append(len(result));return result
        def write(self,data):
            n=self.inner.write(data);writes.append(n);return n
    def connect(*a,**kw):
        con=orig_connect(*a,**kw);con.set_trace_callback(sql.append);return con
    def open_path(path,*a,**kw):
        original=orig_open(path,*a,**kw)
        return Tracked(original) if path==log._jsonl_path() else original
    with ExitStack() as stack:
        stack.enter_context(patch.object(sqlite3,"connect",connect))
        stack.enter_context(patch.object(Path,"open",open_path))
        start=time.monotonic_ns()
        r=log.append_autonomy_audit(record(number,"measure"))
        elapsed=time.monotonic_ns()-start
    history_selects=[v for v in sql if v.lstrip().upper().startswith("SELECT") and
                     "AUTONOMY_AUDIT_LOG" in v.upper()]
    assert r["mirror_persisted"] and reads==[1] and len(writes)==1 and not history_selects
    return {"after_rows":number, "mirror_bytes_read":sum(reads),"new_bytes_written":sum(writes),
            "history_sql_selects":len(history_selects),"append_ms":round(elapsed/1e6,3)}


def run():
    from app.domain.autonomy import audit_log as log
    root=Path(os.environ["XCAGI_AUTONOMY_DATA_DIR"])
    mirror,db=log._jsonl_path(), log._db_path()
    assert db.parent == mirror.parent == root
    report={"source_sha":os.environ["PROBE_SOURCE_SHA"],"python":sys.version.split()[0],
            "sqlite":sqlite3.sqlite_version,"platform":sys.platform}
    for i in range(128):
        assert log.append_autonomy_audit(record(i,"initial"))["mirror_persisted"]
    prefix=mirror.read_bytes()
    measured=[measured_append(log,128)]
    fault=concurrently(["fault"],str(root))
    assert len(fault[0][2])==17
    assert mirror.read_bytes().startswith(prefix)
    before_restore=mirror.read_bytes()
    output=concurrently(["write"]*4+["restore"]*2,str(root))
    repaired=sum(sum(values) for mode,pid,values in output if mode=="restore")
    writes=[i for mode,pid,values in output if mode=="write" for i in values]
    assert len(writes)==len(set(writes))==128 and repaired==17
    assert mirror.read_bytes().startswith(before_restore) and log.reconcile_autonomy_audit_mirror()==0
    snapshot=compare(log)
    assert snapshot["rows"]==274
    report["concurrent"]={**snapshot,"separate_writer_processes":4,"separate_repair_processes":2,
          "failed_mirror_receipts":len(fault[0][2]),"recovered":repaired,"repeat_repair":0,
          "preserved_original_prefix_bytes":len(before_restore),"preserved_prefix_sha256":digest(before_restore)}
    for i in range(8192-274):
        assert log.append_autonomy_audit(record(i,"long"))["mirror_persisted"]
    measured.append(measured_append(log,8192))
    start=time.monotonic()
    assert log.reconcile_autonomy_audit_mirror()==0
    report["full_repair_check_ms"]=round((time.monotonic()-start)*1000,3)
    report["long"]=compare(log)
    assert report["long"]["rows"]==8193
    report["normal_appends"]=measured
    report["append_only_rejections"]=[]
    for stmt in ["UPDATE autonomy_audit_log SET outcome=outcome WHERE id=1",
                 "DELETE FROM autonomy_audit_log WHERE id=1"]:
        with closing(sqlite3.connect(db)) as conn:
            try: conn.execute(stmt)
            except sqlite3.IntegrityError as exc:
                assert "append-only" in str(exc)
                report["append_only_rejections"].append(stmt.split()[0])
            else: raise AssertionError(stmt)
    assert compare(log)==report["long"]
    return report


if __name__=="__main__":
    with tempfile.TemporaryDirectory(prefix="isolated-audit-495-") as directory:
        os.environ["XCAGI_AUTONOMY_DATA_DIR"]=directory
        os.environ.pop("XCAGI_AUTONOMY_AUDIT_DB_PATH",None)
        os.environ.pop("XCAGI_AUTONOMY_AUDIT_LOG_PATH",None)
        result=run()
        from app.domain.autonomy import audit_log
        if len(sys.argv) == 3:
            with zipfile.ZipFile(sys.argv[2], "w", compression=zipfile.ZIP_DEFLATED) as z:
                for path in (audit_log._db_path(), audit_log._jsonl_path()):
                    z.write(path, arcname=path.name)
    Path(sys.argv[1]).write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n")
    print(json.dumps(result,ensure_ascii=False))
