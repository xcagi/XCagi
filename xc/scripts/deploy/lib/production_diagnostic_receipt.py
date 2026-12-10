"""Public-safe deployment receipt; never forward raw health or log text."""

import json
import re
import sys

MAX_PAYLOAD = 256 * 1024
STATUSES = ("healthy", "degraded", "unhealthy")
PHASES = ("verified", "verify_failed", "apply_failed")


def obj(value):
    return value if isinstance(value, dict) else {}


def sha(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) else None


def status(value):
    return value if value in STATUSES else "unknown"


def component_status(components, name):
    ok = obj(components.get(name)).get("ok")
    return "ready" if ok is True else "not_ready" if ok is False else "unknown"


def receipt(raw, expected, phase):
    payload = {}
    probe = "unavailable"
    if raw:
        probe = "invalid_payload"
        if len(raw) <= MAX_PAYLOAD:
            try:
                decoded = json.loads(raw)
                if isinstance(decoded, dict):
                    payload, probe = decoded, "received"
            except (ValueError, RecursionError):
                pass
    runtime = obj(payload.get("runtime"))
    components = obj(runtime.get("components"))
    build = obj(payload.get("build")) or payload
    observed = sha(build.get("git_sha"))
    expected = sha(expected)
    blockers = runtime.get("blockers")
    return {
        "schema": "production_deploy_diagnostic_v1",
        "phase": phase if phase in PHASES else "unknown",
        "probe": probe,
        "expected_sha": expected,
        "observed_sha": observed,
        "sha_match": expected == observed if expected and observed else None,
        "health": status(payload.get("status")),
        "runtime": status(runtime.get("status")),
        "required_blockers_present": bool(blockers) if isinstance(blockers, list) else None,
        "dispatcher": component_status(components, "agent_task_dispatcher"),
        "scheduler": component_status(components, "employee_scheduler"),
        "database": "not_observed",
        "redis": "not_observed",
        "model_settlement": "not_observed",
        "sse": "not_observed",
        "detailed_logs": "not_collected",
    }


def main():
    expected, phase = sys.argv[1:]
    raw = sys.stdin.buffer.read(MAX_PAYLOAD + 1)
    print("[production-diagnostic] " + json.dumps(receipt(raw, expected, phase), sort_keys=True))


if __name__ == "__main__":
    main()
