"""POSIX subprocess fixture for the pinned Xiaox SDK transport contract."""

import os
import sys

import pytest


@pytest.fixture
def fake_runtime(tmp_path):
    # The integration speaks the actual SDK protocol. It never talks to a model
    # provider; this test does not substitute for packaged-runtime acceptance.
    if os.name == "nt":
        pytest.skip("The process contract fixture uses a POSIX executable script")
    pytest.importorskip("openai_codex")
    path = tmp_path / "fake-xiaox"
    log = tmp_path / "protocol.jsonl"
    source = """
import json, os, sys
from pathlib import Path
log = Path(LOG_PATH)
with log.open("a") as out:
    out.write(json.dumps({"runtime_env":dict(os.environ), "cwd":os.getcwd()}) + "\\n")
def send(value):
    print(json.dumps(value), flush=True)
def notify(method, params):
    send({"method": method, "params": params})
def turn(status="inProgress"):
    return {"id": "turn-1", "items": [], "itemsView": "full", "status": status}
def finish(status="completed"):
    notify("turn/completed", {"threadId": "thread-1", "turn": turn(status)})
def thread():
    return {"id":"thread-1","sessionId":"thread-1","cliVersion":"0.171.0", "createdAt":1,
      "updatedAt":1,"cwd":os.getcwd(),"ephemeral":False,"modelProvider":"xcmax_gateway",
      "preview":"","source":"unknown","status":{"type":"idle"},"turns":[]}
read_count = 0
for line in sys.stdin:
    msg = json.loads(line)
    with log.open("a") as out:
        out.write(json.dumps(msg) + "\\n")
    method = msg.get("method")
    if method == "initialize":
        send({"id":msg["id"],"result":{"userAgent":"xiaox/0.171.0"}})
    elif method in ("thread/start", "thread/resume"):
        p = msg["params"]
        send({"id":msg["id"],"result":{"thread":thread(),"model":p["model"],
          "modelProvider":p["modelProvider"],"cwd":os.getcwd(),"approvalPolicy":"never",
          "approvalsReviewer":"user","sandbox":{"type":"readOnly"},"instructionSources":[]}})
    elif method == "thread/inject_items":
        send({"id":msg["id"],"result":{}})
    elif method == "turn/start":
        inputs = msg["params"]["input"]
        mode = inputs[0]["text"] if inputs else "tool-output"
        if mode == "tool-output" and msg["params"].get("toolOutput", {}).get("output") == "__reject_tool_output__":
            send({"id":msg["id"],"error":{"code":-32602,"message":"Unsupported toolOutput"}})
            continue
        send({"id":msg["id"],"result":{"turn":turn()}})
        notify("turn/started", {"threadId":"thread-1", "turn":turn()})
        if mode == "disconnect":
            sys.exit(0)
        if mode in ("late-terminal-receipt", "still-running-receipt"):
            notify("item/agentMessage/delta", {"threadId":"thread-1","turnId":"turn-1",
              "itemId":"message-1","delta":"draft"})
            continue
        if mode in ("late-message", "delta-only"):
            if mode == "late-message":
                notify("item/started", {"threadId":"thread-1","turnId":"turn-1",
                  "item":{"type":"agentMessage","id":"message-1","text":"","phase":"final_answer"}})
            else:
                notify("item/agentMessage/delta", {"threadId":"thread-1","turnId":"turn-1",
                  "itemId":"message-1","delta":"unverified draft"})
            finish()
            continue
        if mode == "approval":
            send({"id":"approval-1","method":"item/commandExecution/requestApproval",
              "params":{"threadId":"thread-1","turnId":"turn-1","itemId":"shell-1"}})
        elif mode != "wait":
            notify("item/completed", {"threadId":"thread-1","turnId":"turn-1",
              "item":{"type":"agentMessage","id":"message-1","text":"verified receipt","phase":"final_answer"}})
            finish("failed" if mode == "failure" else "completed")
    elif method == "thread/read":
        saved = thread()
        read_count += 1
        pending = mode == "still-running-receipt" or (mode == "late-terminal-receipt" and read_count == 1)
        terminal = turn("inProgress" if pending else "completed")
        terminal["items"] = [{"type":"agentMessage","id":"message-1","text":"readback reply","phase":"final_answer"}]
        saved["turns"] = [terminal]
        send({"id":msg["id"],"result":{"thread":saved}})
    elif method == "turn/interrupt":
        send({"id":msg["id"],"result":{}})
        finish("interrupted")
    elif method == "thread/compact/start":
        send({"id":msg["id"],"result":{}})
        notify("turn/started", {"threadId":"thread-1", "turn":turn()})
        notify("item/completed", {"threadId":"thread-1","turnId":"turn-1",
          "item":{"type":"contextCompaction","id":"compact-1"}})
        finish()
    elif msg.get("id") == "approval-1":
        finish()
""".replace("LOG_PATH", repr(str(log)))
    path.write_text(f"#!{sys.executable}\n" + source, encoding="utf-8")
    path.chmod(0o700)
    return path, log
