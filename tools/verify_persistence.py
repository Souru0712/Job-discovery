"""Prove that data survives a restart, a recreated container and a killed server, also in the middle of an import.

Interrupts the engine's PostgreSQL only.

Works in a temporary database and removes it afterwards. Prints one JSON line per step.
"""
from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

import psycopg

from automation_engine.core.settings import PROJECT_ROOT, Settings, get_settings
from automation_engine.storage.database import Role, check_database, connect
from automation_engine.storage.migrations import expected_revision
from automation_engine.workflows.job_search import flows, ingest, recovery
from tools.schema_db import temporary_database

ADVERTS = 50_000  # enough for a load of several seconds
SAMPLE_SOURCE = """INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES ('csv:sample', 'csv', false);
    INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
        SELECT job_source_id, 'Sample Person', current_date, 'synthetic data', 'permitted', 'permitted', 'approved', 'test', current_date + 1 FROM job_sources;
    UPDATE job_sources SET is_enabled = true"""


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
    kill_during_load(settings)
    print("all committed rows survived, nothing uncommitted did, and the interrupted import was completed from Bronze")
    return 0


def kill_during_load(settings: Settings) -> None:
    """Kill the server while it loads a batch, then let recovery finish the import without the source file."""
    with temporary_database() as name, TemporaryDirectory() as folder, ThreadPoolExecutor(1) as pool:
        here, root, file = settings.model_copy(update={"db_name": name}), Path(folder, "data"), Path(folder, "jobs.csv")
        text = "synthetic description " * 20
        file.write_text("title,company,url,description\n" + "".join(f"Engineer {i},Company {i % 500},https://example.com/{i},{text}\n" for i in range(ADVERTS)), encoding="utf-8")
        with connect(here, Role.APP) as conn:
            conn.execute(SAMPLE_SOURCE)

        def run_import() -> object:
            with ingest.pipeline_connection(here) as conn:
                return flows.import_csv(conn, root, "csv:sample", file)

        running = pool.submit(run_import)
        with connect(here, Role.ADMIN, autocommit=True) as watcher:
            # The bulk copy is over and the job tables are being filled.
            while not watcher.execute("SELECT 1 FROM pg_stat_activity WHERE datname = %s AND usename = %s AND query LIKE '%%INSERT INTO source_listings%%' AND pid <> pg_backend_pid()", (name, Role.APP)).fetchone():
                if running.done():
                    raise RuntimeError(f"the import ended before it could be interrupted: {running.exception()}")
                time.sleep(0.01)
        started = time.perf_counter()
        compose("kill", "-s", "SIGKILL", "postgres")
        if not isinstance(running.exception(timeout=60), psycopg.OperationalError):
            raise RuntimeError("the import did not notice the killed server")
        compose("up", "-d", "--wait")
        file.unlink()  # recovery must not need the source

        with connect(here, Role.APP, wait_seconds=60, autocommit=True) as conn:
            ready = time.perf_counter() - started
            state = conn.execute("SELECT (SELECT string_agg(status, ',') FROM ingestion_batches), (SELECT count(*) FROM job_listings), (SELECT count(*) FROM companies)").fetchone()
        assert state == ("stored", 0, 0), f"expected a stored batch and no trace of the load, found {state}"
        with ingest.pipeline_connection(here) as conn:
            started = time.perf_counter()
            report = flows.recover_batches(conn, root)
            recovered = time.perf_counter() - started
            assert (report.loaded, report.problems) == (1, []), report
            assert recovery.verify(conn, root) == (1, [])
            counts = conn.execute("SELECT (SELECT count(*) FROM job_listings), (SELECT count(*) FROM source_listings), (SELECT count(*) FROM job_listing_snapshots)").fetchone()
            assert counts == (ADVERTS,) * 3, counts
        print(json.dumps({"step": "kill -9 while loading a batch", "rows": ADVERTS, "seconds_until_usable": round(ready, 2), "seconds_to_recover": round(recovered, 2)}))


if __name__ == "__main__":
    raise SystemExit(main())
