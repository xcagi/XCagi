"""Start either Windows development launcher with database settings inherited by CMD."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.utils.deployment import load_project_dotenv


def write_parent_cmd_values(delayed: bool) -> int:
    """Write fixed-name assignments to the calling FOR /F pipe; never display DSNs."""
    if sys.stdout.isatty():
        raise SystemExit("This mode requires the Windows launcher pipe.")
    if os.name == "nt":
        import ctypes

        code_page = ctypes.windll.kernel32.GetConsoleOutputCP()
        if code_page:
            sys.stdout.reconfigure(encoding=f"cp{code_page}")
    lines = []
    for key in ("DATABASE_URL", "VECTOR_DB_URL"):
        value = os.environ.get(key)
        if value is None:
            continue
        if "\r" in value or "\n" in value:
            raise SystemExit("A database URL must fit on a single line in CMD.")
        # CMD scans FOR variable values for ^ and ! only when delayed expansion
        # is on and the token contains an exclamation mark.
        if delayed and "!" in value:
            value = value.replace("^", "^^").replace("!", "^!")
        assignment = f"{key}={value}"
        try:
            size = len(assignment.encode(sys.stdout.encoding))
        except UnicodeEncodeError:
            raise SystemExit("Database URL cannot be represented by this console code page.") from None
        if size > 8000:
            raise SystemExit("Database URL exceeds the CMD command length limit.")
        lines.append(assignment)
    for line in lines:
        print(line)
    print("_XCAGI_DB_ENV_READ=1")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("launcher", choices=("start-xcagi.bat", "xcagi-backend.cmd", "parent-cmd"))
    parser.add_argument("--delayed", action="store_true")
    args = parser.parse_args()
    inherited = os.environ.copy()
    load_project_dotenv(ROOT)
    if args.launcher == "parent-cmd":
        return write_parent_cmd_values(args.delayed)
    for key in ("DATABASE_URL", "VECTOR_DB_URL"):
        if key in os.environ:
            inherited[key] = os.environ[key]
    # CMD receives credentials only in its environment. Keep the command line fixed.
    return subprocess.call(
        [inherited.get("ComSpec", "cmd.exe"), "/d", "/c", args.launcher, "--resolved-database-env"],
        cwd=ROOT / "XCAGI",
        env=inherited,
    )


if __name__ == "__main__":
    raise SystemExit(main())
