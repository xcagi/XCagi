"""Collect only the exact baseline node IDs and keep candidate collection/phase receipts."""
import json
import os
from collections import Counter
from pathlib import Path

import pytest


def _output(name, value):
    path = Path(os.environ["REPLAY_OUTPUT"]) / name
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def pytest_configure(config):
    config._replay_requested = set(json.loads(Path(os.environ["REPLAY_REQUEST"]).read_text()))
    config._replay_phases = {}
    config._replay_collected = set()


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session, config, items):
    wanted = config._replay_requested
    selected, other = [], []
    for item in items:
        (selected if item.nodeid in wanted else other).append(item)
    config._replay_collected.update(item.nodeid for item in selected)
    config.hook.pytest_deselected(items=other)
    items[:] = selected
    counts = Counter(item.nodeid for item in selected)
    if any(n != 1 for n in counts.values()):
        raise pytest.UsageError("duplicate candidate node IDs")
    _output("selection.json", {"requested": sorted(wanted), "selected": sorted(counts),
                               "missing": sorted(wanted - counts.keys())})


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    report = (yield).get_result()
    phases = item.config._replay_phases.setdefault(item.nodeid, {})
    phases[report.when] = {"outcome": report.outcome, "wasxfail": str(getattr(report, "wasxfail", ""))}


def pytest_sessionfinish(session, exitstatus):
    config = session.config
    outcomes = {}
    for nodeid, phases in config._replay_phases.items():
        if any(p["outcome"] == "failed" for p in phases.values()):
            outcome = "error" if any(phases.get(k, {}).get("outcome") == "failed" for k in ("setup","teardown")) else "failure"
        elif any(p["outcome"] == "skipped" or p["wasxfail"] for p in phases.values()):
            outcome = "skipped_or_xfail"
        elif all(phases.get(k, {}).get("outcome") == "passed" for k in ("setup","call","teardown")):
            outcome = "passed"
        else:
            outcome = "incomplete"
        outcomes[nodeid] = {"outcome": outcome, "phases": phases}
    missing = config._replay_requested - outcomes.keys()
    _output("phases.json", {"pytest_exit": int(exitstatus), "outcomes": outcomes, "missing_execution": sorted(missing)})
    if not exitstatus and (missing or any(v["outcome"] != "passed" for v in outcomes.values())):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
