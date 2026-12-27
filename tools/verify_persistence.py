"""Prove that data survives a restart, a recreated container and a killed server. Interrupts the engine's PostgreSQL only.

Works in a temporary database and removes it afterwards. Prints one JSON line per step.
"""
from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable

from automation_engine.core.settings import PROJECT_ROOT, get_settings
from automation_engine.storage.database import Role, check_database, connect
from automation_engine.storage.migrations import expected_revision
from tools.schema_db import temporary_database


def compose(*args: str) -> str:
    """Run Docker Compose for this project and return its output."""
    result = subprocess.run(["docker", "compose", *args], cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"docker compose {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout


def main() -> int:
    """Run the steps in order; any lost or resurrected row raises."""
    settings = get_settings()
    with temporary_database() as name:
        expected: list[str] = []

        def commit(label: str) -> None:
            with connect(settings, Role.APP, dbname=name) as conn:
                conn.execute("INSERT INTO companies (name, normalized_name) VALUES (%s, %s)", (f"Société {label} 数据", label))
            expected.append(label)

        def verify(step: str, interrupt: Callable[[], object]) -> None:
            container = compose("ps", "-q", "postgres").strip()
            started = time.perf_counter()
            interrupt()
            with connect(settings, Role.APP, dbname=name, wait_seconds=60) as conn:
                ready = time.perf_counter() - started
                rows = [r[0] for r in conn.execute("SELECT normalized_name FROM companies ORDER BY company_id")]
                intact = conn.execute("SELECT bool_and(name = 'Société ' || normalized_name || ' 数据') FROM companies").fetchone()
                failures = conn.execute("SELECT sum(checksum_failures) FROM pg_stat_database").fetchone()
            assert rows == expected, f"{step}: expected {expected}, found {rows}"
            assert intact == (True,) and failures == (0,), f"{step}: damaged data"
            real = check_database(settings, expected_revision())
            assert not real.problems, f"{step}: {real.problems}"
            print(json.dumps({"step": step, "rows": len(rows), "seconds_until_usable": round(ready, 2),
                              "new_container": compose("ps", "-q", "postgres").strip() != container}))

        commit("before_restart")
        verify("restart", lambda: compose("restart", "postgres"))

        commit("before_recreate")
        verify("down and up", lambda: (compose("down"), compose("up", "-d", "--wait")))

        commit("before_kill")
        with connect(settings, Role.APP, dbname=name) as open_transaction:
            open_transaction.execute("INSERT INTO companies (name, normalized_name) VALUES ('never committed', 'never_committed')")
            verify("kill -9 with an open transaction", lambda: (compose("kill", "-s", "SIGKILL", "postgres"), compose("up", "-d", "--wait")))
            open_transaction.close()
        if "automatic recovery in progress" not in compose("logs", "--since", "2m", "postgres"):
            raise RuntimeError("the kill did not cause a crash recovery, so the test proved nothing")
    print("all committed rows survived, the uncommitted one did not")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
