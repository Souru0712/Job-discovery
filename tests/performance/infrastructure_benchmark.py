"""Measure connection, commit and migration cost on the configured server. Run: python -m tests.performance.infrastructure_benchmark"""
from __future__ import annotations

import json
import statistics
import time
from collections.abc import Callable

from automation_engine.core.settings import get_settings
from automation_engine.storage.database import Role, connect
from automation_engine.storage.migrations import migrate
from tools.schema_db import temporary_database


def report(metric: str, unit: str, repeats: int, action: Callable[[], object]) -> None:
    """Time an action after one warm-up and print median and 95th percentile."""
    action()
    times = []
    for _ in range(repeats):
        started = time.perf_counter()
        action()
        times.append((time.perf_counter() - started) * (1000 if unit == "ms" else 1))
    print(json.dumps({"metric": metric, "unit": unit, "repeats": repeats, "median": round(statistics.median(times), 3),
                      "p95": round(statistics.quantiles(times, n=20)[-1], 3)}))


def main() -> None:
    settings = get_settings()
    with temporary_database() as name:
        report("connection_latency_ms", "ms", 50, lambda: connect(settings, Role.APP, dbname=name).close())
        with connect(settings, Role.APP, dbname=name, autocommit=True) as conn:
            report("round_trip_latency_ms", "ms", 500, lambda: conn.execute("SELECT 1").fetchone())
            report("commit_latency_ms", "ms", 200, lambda: conn.execute("INSERT INTO companies (name, normalized_name) VALUES ('x', gen_random_uuid()::text)"))

    times = []
    for _ in range(6):
        with temporary_database(migrated=False) as empty:
            started = time.perf_counter()
            migrate(settings, empty)
            times.append(time.perf_counter() - started)
    print(json.dumps({"metric": "migration_duration_seconds", "unit": "s", "repeats": 5, "median": round(statistics.median(times[1:]), 3), "p95": round(max(times[1:]), 3)}))


if __name__ == "__main__":
    main()
