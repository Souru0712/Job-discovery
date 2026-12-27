"""The run ledger: which runs and stages happened, how long they took and how many rows they passed on."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from importlib.metadata import version

import psycopg

from automation_engine.core.errors import EngineError, describe_error
from automation_engine.core.logs import log_context
from automation_engine.core.settings import PROJECT_ROOT


@lru_cache(maxsize=1)
def code_version() -> str:
    """Return the Git commit, marked when files were changed, or the package version outside a checkout."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed arguments
            ["git", "describe", "--always", "--dirty"],  # noqa: S607 - git has no fixed location
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=10, check=True,
        )  # fmt: skip
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return version("automation-engine")


def safe_message(error: BaseException) -> str:
    """Describe an error for storage. The text of an unexpected exception can quote the data that caused it."""
    if isinstance(error, EngineError | psycopg.Error):
        return describe_error(error)
    if isinstance(error, OSError):
        return error.strerror or type(error).__name__
    return type(error).__name__


@contextmanager
def pipeline_run(conn: psycopg.Connection, flow_name: str) -> Iterator[int]:
    """Record a run. A run that dies without reaching the end is closed by the next recovery."""
    row = conn.execute(
        """INSERT INTO pipeline_runs (flow_name, trigger_type, logical_date, code_version)
           VALUES (%s, 'manual', %s, %s) RETURNING run_id""",
        (flow_name, datetime.now(UTC).date(), code_version()),
    ).fetchone()
    assert row is not None  # noqa: S101 - narrows the type; RETURNING always gives a row
    run_id: int = row[0]
    with log_context(run_id=run_id):
        try:
            yield run_id
        except Exception as error:
            _fail(
                conn,
                "UPDATE pipeline_runs SET status = 'failed', finished_at = now(), error_message = %s WHERE run_id = %s",
                (safe_message(error), run_id),
            )
            raise
        conn.execute("UPDATE pipeline_runs SET status = 'succeeded', finished_at = now() WHERE run_id = %s", (run_id,))


@dataclass
class Task:
    """Row counts that the stage fills in."""

    rows_in: int | None = None
    rows_out: int | None = None
    rows_rejected: int | None = None


@contextmanager
def task(conn: psycopg.Connection, run_id: int, name: str, key: str = "", attempt: int = 1) -> Iterator[Task]:
    """Record one attempt of one stage."""
    row = conn.execute(
        "INSERT INTO pipeline_tasks (run_id, task_name, task_key, attempt) VALUES (%s, %s, %s, %s) RETURNING task_id",
        (run_id, name, key, attempt),
    ).fetchone()
    assert row is not None  # noqa: S101 - narrows the type; RETURNING always gives a row
    counts = Task()
    try:
        yield counts
    except Exception as error:
        _fail(
            conn,
            """UPDATE pipeline_tasks SET status = 'failed', finished_at = now(), error_class = %s, error_message = %s
               WHERE task_id = %s""",
            (type(error).__name__, safe_message(error), row[0]),
        )
        raise
    conn.execute(
        """UPDATE pipeline_tasks SET status = 'succeeded', finished_at = now(), rows_in = %s, rows_out = %s,
               rows_rejected = %s WHERE task_id = %s""",
        (counts.rows_in, counts.rows_out, counts.rows_rejected, row[0]),
    )


def close_interrupted(conn: psycopg.Connection, current_run_id: int) -> int:
    """Fail runs and stages that never ended. Only valid under the pipeline lock, when no other run can be alive."""
    conn.execute(
        """UPDATE pipeline_tasks SET status = 'failed', finished_at = now(), error_class = 'Interrupted'
           WHERE status = 'running' AND run_id <> %s""",
        (current_run_id,),
    )
    return conn.execute(
        """UPDATE pipeline_runs SET status = 'failed', finished_at = now(), error_message = 'Interrupted'
           WHERE status = 'running' AND run_id <> %s""",
        (current_run_id,),
    ).rowcount


def _fail(conn: psycopg.Connection, query: str, parameters: tuple[object, ...]) -> None:
    # The original error is already on its way up. If the connection is what broke, the next recovery closes the row.
    with suppress(psycopg.OperationalError):
        conn.execute(query, parameters)
