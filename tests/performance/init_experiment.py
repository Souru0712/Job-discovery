"""What does the end of a foreign process do to PostgreSQL in a container, with and without an init process?

Run: python -m tests.performance.init_experiment
Uses only the Docker project automation-engine-drill, with invented rows, and removes it afterwards. Prints one JSON line per case.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from psycopg import OperationalError

from automation_engine.core.errors import DatabaseUnavailableError
from automation_engine.core.settings import PROJECT_ROOT
from automation_engine.storage.database import Role, connect
from tools import restore_drill
from tools.restore_drill import CONTAINER, DrillEnvironment, docker

REPEATS = 3
# In the first four, the shell ends first, so process 1 of the container inherits its child.
ORPHANS = {
    "orphan killed by a signal": "sleep 30 & kill -9 $!",
    "orphan ends with code 2": "(sleep 0.3; exit 2) &",
    "orphan ends with code 1": "(sleep 0.3; exit 1) &",
    "orphan ends normally": "(sleep 0.3; exit 0) &",
}


def shell(script: str) -> None:
    subprocess.run(["docker", "exec", CONTAINER, "sh", "-c", script], capture_output=True)


def single_process_killed_inside() -> None:
    """The way this project starts programs: `docker exec` runs exactly one process."""
    client = subprocess.Popen(["docker", "exec", CONTAINER, "sleep", "33"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.7)
    shell("for p in /proc/[0-9]*; do [ \"$(tr '\\0' ' ' < $p/cmdline 2>/dev/null)\" = 'sleep 33 ' ] && kill -9 ${p#/proc/}; done")
    client.wait(10)


def client_killed_during_dump() -> None:
    client = subprocess.Popen(["docker", "exec", CONTAINER, "pg_dump", "-U", "postgres", "-d", "postgres"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    assert len(client.stdout.read(1_000_000)) == 1_000_000, "the dump must be running"
    client.kill()
    client.wait(10)
    client.stdout.close()


def shell_with_child_killed() -> None:
    """A pipeline in a container whose shell is killed: both children become orphans, but end by themselves."""
    shell("sh -c 'sleep 0.5 | sleep 0.5' & sleep 0.1; kill -9 $!")


CASES = {name: lambda script=script: shell(script) for name, script in ORPHANS.items()}
CASES |= {"shell of a pipeline killed": shell_with_child_killed, "single process killed": single_process_killed_inside, "docker client killed during pg_dump": client_killed_during_dump}


def server(settings) -> tuple:
    """Wait for the server, and return its start and the last time its statistics were reset, which a crash does."""
    for _ in range(200):
        try:
            with connect(settings, Role.ADMIN, dbname="postgres") as conn:
                return conn.execute("SELECT pg_postmaster_start_time(), stats_reset FROM pg_stat_bgwriter").fetchone()
        except (DatabaseUnavailableError, OperationalError):
            time.sleep(0.2)
    raise RuntimeError("the server did not come back")


def crashed(settings, action) -> bool:
    """Run the action next to an open session. Both signs of a crash must agree."""
    before = server(settings)
    with connect(settings, Role.ADMIN, dbname="postgres", autocommit=True) as conn:
        action()
        time.sleep(1.5)
        try:
            conn.execute("SELECT 1")
            lost = False
        except OperationalError:
            lost = True
    after = server(settings)
    assert after[0] == before[0], "the start time changes only if the container restarts"
    assert (after != before) == lost, "a lost session and reset statistics must come together"
    return lost


def log_since(moment: float) -> str:
    return subprocess.run(["docker", "logs", "--since", f"{moment:.3f}", CONTAINER], capture_output=True, text=True).stderr


def measure(init: bool) -> None:
    with DrillEnvironment() as drill:
        settings = drill.settings
        with connect(settings, Role.ADMIN, dbname="postgres") as conn:
            conn.execute("CREATE TABLE filler AS SELECT i, repeat('x', 100) AS text FROM generate_series(1, 500000) i")  # 50 MB, so that a dump lasts
        first = docker("exec", CONTAINER, "cat", "/proc/1/comm").strip()
        for name, action in CASES.items():
            results = [crashed(settings, action) for _ in range(REPEATS)]
            print(json.dumps({"init": init, "process 1": first, "case": name, "crashes": f"{sum(results)} of {REPEATS}"}), flush=True)
        for name, stop in {"container stopped": ("stop", "--timeout", "60"), "container killed": ("kill",)}.items():
            server(settings)
            moment, started = time.time(), time.perf_counter()
            docker(*stop, CONTAINER)
            seconds = time.perf_counter() - started
            code = docker("inspect", "--format", "{{.State.ExitCode}}", CONTAINER).strip()
            docker("start", CONTAINER)
            server(settings)
            log = log_since(moment)
            print(json.dumps({"init": init, "process 1": first, "case": name, "seconds": round(seconds, 2), "exit code": code, "clean shutdown": "database system is shut down" in log,
                              "recovery at next start": "not properly shut down" in log, "ready again": True}), flush=True)


def main() -> None:
    original = (PROJECT_ROOT / "compose.drill.yaml").read_text(encoding="utf-8")
    assert original.count("    init: true\n") == 1
    for init in (False, True):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "compose.drill.yaml").write_text(original.replace("    init: true\n", f"    init: {str(init).lower()}\n"), encoding="utf-8")
            with patch.object(restore_drill, "PROJECT_ROOT", Path(folder)):
                measure(init)


if __name__ == "__main__":
    main()
