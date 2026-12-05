import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


plan = Path(sys.argv[1])
group = sys.argv[2]
all_groups = json.loads(plan.read_text())
output = Path(os.environ["REPLAY_OUTPUT"])
output.mkdir(parents=True, exist_ok=True)
candidate = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
assert candidate == all_groups["candidate"] == os.environ["BACKEND_SOURCE_SHA"]
fixture_head = subprocess.check_output(["git","-C",str(Path(os.environ["GITHUB_WORKSPACE"]) / "sibling-xcmax"),"rev-parse","HEAD"],text=True).strip()
assert fixture_head == all_groups["fixture"]
requested = all_groups["groups"][group]
assert requested and len(requested) == len(set(requested))
request = output / "requested.json"
request.write_text(json.dumps(requested, ensure_ascii=False, indent=2) + "\n")
env = {**os.environ, "REPLAY_REQUEST": str(request),
       "PYTHONPATH": os.pathsep.join((str(Path(__file__).resolve().parent),str(Path.cwd()),os.environ.get("PYTHONPATH", "")))}
files = sorted({s.split("::", 1)[0] for s in requested})
assert all(Path(s).is_file() and s.startswith("tests/") for s in files)
identity = {"candidate": candidate, "qa_commit": os.environ["GITHUB_SHA"], "fixture": fixture_head,
            "group": group, "run": os.environ["GITHUB_RUN_ID"], "attempt": os.environ["GITHUB_RUN_ATTEMPT"],
            "plan_sha256": sha(plan), "requested_count": len(requested)}
(output / "identity.json").write_text(json.dumps(identity, indent=2) + "\n")
outcome = subprocess.run([sys.executable,"-m","pytest","-q","-p","select_failed","--cov","--cov-branch","--cov-fail-under=0",
                          "--cov-report=","--junitxml=" + str(output / "results.xml"),*files],env=env)
sys.exit(outcome.returncode)
