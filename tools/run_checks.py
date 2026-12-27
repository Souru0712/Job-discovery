"""Run every check, with independent parts in parallel. Exit code 0 means all of them passed."""
from __future__ import annotations

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from automation_engine.core.settings import PROJECT_ROOT

PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
SCHEMA = "tests/integration/test_schema.py"
DEPENDENCIES = "tests/integration/test_dependencies.py"
SCRIPTS = Path(sys.executable).parent
PARTS = {
    "lint": [str(SCRIPTS / "ruff"), "check", "."],
    "format": [str(SCRIPTS / "ruff"), "format", "--check", "src", "migrations"],
    "types": [str(SCRIPTS / "mypy")],
    "unit": [*PYTEST, "tests/unit"],
    # Slow parts run apart from the rest. "integration" is everything the later lines do not name, so a new test always runs.
    "integration": [*PYTEST, "tests/integration", f"--ignore={SCHEMA}", "-k", "not prefect and not dbt"],
    "schema": [*PYTEST, SCHEMA],
    "dbt": [*PYTEST, DEPENDENCIES, "-k", "dbt"],
    "prefect": [*PYTEST, DEPENDENCIES, "-k", "prefect"],
}


def run(part: str) -> tuple[str, int, float, str]:
    """Run one part and return its name, exit code, duration and output."""
    started = time.perf_counter()
    result = subprocess.run(PARTS[part], cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8")
    return part, result.returncode, time.perf_counter() - started, result.stdout + result.stderr


def main() -> int:
    """Print one line per part, and the output of the parts that failed."""
    started = time.perf_counter()
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, PARTS))
    for part, code, seconds, output in results:
        summary = output.strip().splitlines()[-1] if output.strip() else ""
        print(f"{'ok  ' if code == 0 else 'FAIL'} {part:<12} {seconds:6.1f} s  {summary}")
        if code:
            print(output)
    print(f"total {time.perf_counter() - started:.1f} s")
    return int(any(code for _, code, _, _ in results))


if __name__ == "__main__":
    raise SystemExit(main())
