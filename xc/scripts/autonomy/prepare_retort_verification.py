"""Read the frozen verification protocol from the management service, never the candidate."""

import argparse
import json
import os
import re
from pathlib import Path
from urllib.request import Request, urlopen


def read_request(env, opener):
    request_id = env["PARA_GITHUB_REQUEST_ID"]
    if not re.fullmatch(r"[0-9a-f-]{36}", request_id) or env["GITHUB_RUN_ATTEMPT"] != "1":
        raise ValueError("invalid verification identity")
    request = Request(
        f"https://xiu-ci.com/api/service/mac-control/github-runs/{request_id}",
        headers={"Authorization": "Bearer " + env["MODSTORE_PARA_DISPATCH_TOKEN"]},
    )
    with opener(request, timeout=30) as response:
        state = json.load(response)
    if (
        state.get("request_id") != request_id
        or str(state.get("run_id")) != env["GITHUB_RUN_ID"]
        or state.get("repository") != env["GITHUB_REPOSITORY"]
        or state.get("finished") is not True
        or state.get("conclusion") != "success"
    ):
        raise ValueError("unconfirmed employee execution")
    return {
        "benchmark_protocol": state.get("benchmark_protocol"),
        "target_sha": state.get("target_sha"),
    }


def benchmark_protocol(request):
    protocol = request["benchmark_protocol"]
    if protocol is not None and (not isinstance(protocol, dict) or not protocol):
        raise ValueError("invalid frozen verification protocol")
    return protocol


def validate_protocol(env, request):
    protocol = benchmark_protocol(request)
    with Path(env["GITHUB_OUTPUT"]).open("a") as output:
        if protocol is None:
            output.write("retort=false\n")
            return
        from retort_engine.evolution_contract import digest

        if (
            protocol["request_id"] != env["PARA_GITHUB_REQUEST_ID"]
            or protocol["source_sha"] != env["GITHUB_SHA"]
            or protocol["repository"] != env["GITHUB_REPOSITORY"]
            or digest({k: v for k, v in protocol.items() if k != "protocol_digest"})
            != protocol["protocol_digest"]
            or not re.fullmatch(r"[0-9a-f]{40}", request["target_sha"] or "")
            or request["target_sha"] == protocol["source_sha"]
            or not re.fullmatch(
                r"[a-zA-Z0-9./:_-]+@sha256:[0-9a-f]{64}",
                protocol.get("container_image", ""),
            )
        ):
            raise ValueError("frozen protocol identity or test image mismatch")
        Path(env["RUNNER_TEMP"], "retort-protocol.json").write_text(json.dumps(protocol))
        output.write(
            f"retort=true\ntarget_sha={request['target_sha']}\nimage={protocol['container_image']}\n"
        )


def prepare(env=os.environ, opener=urlopen, *, stage="direct"):
    if stage == "direct":
        validate_protocol(env, read_request(env, opener))
        return
    receipt = Path(env["RUNNER_TEMP"], "retort-request.json")
    if stage == "discover":
        request = read_request(env, opener)
        required = benchmark_protocol(request) is not None
        if required:
            receipt.write_text(json.dumps(request), encoding="utf-8")
        with Path(env["GITHUB_OUTPUT"]).open("a") as output:
            output.write(f"retort={'true' if required else 'false'}\n")
    elif stage == "verify":
        request = json.loads(receipt.read_text(encoding="utf-8"))
        if request["benchmark_protocol"] is None:
            raise ValueError("missing frozen verification protocol")
        validate_protocol(env, request)
    else:
        raise ValueError("unknown verification stage")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=("direct", "discover", "verify"), default="direct")
    prepare(stage=parser.parse_args().stage)
