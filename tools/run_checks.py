"""Run every check, with independent parts in parallel. Exit code 0 means all of them passed."""
from __future__ import annotations

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from automation_engine.core.settings import PROJECT_ROOT

PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
SCHEMA = "tests/integration/test_schema.py"
DEPENDENCIES = "tests/integration/test_dependencies.py"
RECOVERY = "tests/integration/test_recovery.py"
COMMANDS = "tests/integration/test_commands.py"
FAILURES = "tests/failure_injection/test_failures.py"
BACKUP = "tests/integration/test_backup.py"
BACKUP_FAILURES = "tests/failure_injection/test_backup_failures.py"
DRILL = ("tests/integration/test_restore_drill.py", "tests/integration/test_whole_drill.py")
SCRIPTS = Path(sys.executable).parent
PARTS = {  # the longest first, so that short ones run next to them
    # One part, because only one drill can run at a time.
    "drill": [*PYTEST, *DRILL, f"{BACKUP_FAILURES}::TestRestore"],
    "backup fail": [*PYTEST, BACKUP_FAILURES, "-k", "not TestRestore"],
    "failures": [*PYTEST, FAILURES, "-k", "not arbitrary"],
    "random kills": [*PYTEST, FAILURES, "-k", "arbitrary"],
    "lint": [str(SCRIPTS / "ruff"), "check", "."],
    "format": [str(SCRIPTS / "ruff"), "format", "--check", "src", "migrations"],
    "types": [str(SCRIPTS / "mypy")],
    "unit": [*PYTEST, "tests/unit"],
    # Slow parts run apart from the rest. "integration" is everything the later lines do not name, so a new test always runs.
    "integration": [*PYTEST, "tests/integration", f"--ignore={SCHEMA}", f"--ignore={RECOVERY}", f"--ignore={COMMANDS}", *(f"--ignore={path}" for path in (BACKUP, *DRILL)), "-k", "not prefect and not dbt"],
    "recovery": [*PYTEST, RECOVERY],
    "backup": [*PYTEST, BACKUP],
    "commands": [*PYTEST, COMMANDS],
    "schema": [*PYTEST, SCHEMA],
    "dbt": [*PYTEST, DEPENDENCIES, "-k", "dbt"],
    "prefect": [*PYTEST, DEPENDENCIES, "-k", "prefect"],
}


def run(part: str) -> tuple[str, int, float, str, str]:
    """Run one part and return its name, exit code, duration, summary line and output."""
    started = time.perf_counter()
    result = subprocess.run(PARTS[part], cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8")
    # A thread of a passing test can still write to stderr, which must not hide the number of tests.
    summary = (result.stdout.strip() or result.stderr.strip() or "no output").splitlines()[-1]
    return part, result.returncode, time.perf_counter() - started, summary, result.stdout + result.stderr


def main() -> int:
    """Print one line per part as it ends, and the output of the parts that failed."""
    started, failed = time.perf_counter(), False
    with ThreadPoolExecutor(5) as pool:
        for done in as_completed([pool.submit(run, part) for part in PARTS]):
            part, code, seconds, summary, output = done.result()
            print(f"{'ok  ' if code == 0 else 'FAIL'} {part:<12} {seconds:6.1f} s  {summary}", flush=True)
            if code:
                failed = True
                print(output, flush=True)
    print(f"total {time.perf_counter() - started:.1f} s")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
