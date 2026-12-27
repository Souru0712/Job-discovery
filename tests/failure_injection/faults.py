"""Interrupt a real import at a chosen step. Production code has no hooks for this; the drivers underneath it are patched.

A step is every operation that changes something durable or depends on it: SQL statement, copied row, commit, and file operation.
Between two steps nothing on disk or in the database changes, so stopping before each step covers every moment a process can die.

Run as a program, this is the process that gets killed: python -m tests.failure_injection.faults <mode> <step> <flow> <database> <root> <csv>
"""
from __future__ import annotations

import errno
import os
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.transaction import Transaction

from automation_engine.core.settings import Settings, get_settings
from automation_engine.monitoring import ledger
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.job_search import flows, ingest

SOURCE = "csv:manual"
KILLED = 77


class Faults:
    """Counts steps and strikes at one of them. Step 0 never strikes, which records the list of steps."""

    def __init__(self, mode: str, at: int = 0, persistent: bool = False, settings: Settings | None = None) -> None:
        self.mode, self.at, self.persistent = mode, at, persistent
        self.settings = settings or get_settings()  # of the server whose connections are broken
        self.steps: list[str] = []
        self.durable: list[bool] = []  # whether the step changes what a later process finds
        self.struck = False
        self.busy = False

    def step(self, label: str, action: Callable[[], object], conn: psycopg.Connection | None = None, path: Path | None = None, durable: bool = False) -> object:
        if self.busy:  # part of a step that is being counted already, or of the fault itself
            return action()
        self.busy = True
        try:
            self.steps.append(label)
            self.durable.append(durable)
            # A persistent fault affects everything of its kind from then on, such as a disk that stays full.
            hit = len(self.steps) == self.at or (self.persistent and self.struck and label[:4] == self.steps[self.at - 1][:4])
            if not hit:
                return action()
            if not self.struck:
                print(f"struck {label}", flush=True)  # lets the caller of a killed process check that the right step was hit
            self.struck = True
            return getattr(self, self.mode)(action, conn, path)
        finally:
            self.busy = False

    # --- what can go wrong

    def kill(self, action, conn, path):
        """The process dies: no cleanup, no exception handlers. The operating system closes its connection."""
        os._exit(KILLED)

    def torn_write(self, action, conn, path):
        """The computer loses power before the file is flushed: only its first half reached the disk."""
        with path.open("r+b") as file:
            file.truncate(path.stat().st_size // 2)
        os._exit(KILLED)

    def disconnect(self, action, conn, path):
        """The database goes away before the statement."""
        terminate(conn, self.settings)
        return action()

    def lose_reply(self, action, conn, path):
        """The statement succeeds, but the connection breaks before the client learns that."""
        action()
        terminate(conn, self.settings)
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    def io_error(self, action, conn, path):
        """The disk is full, or another program holds the file."""
        raise OSError(errno.ENOSPC, "No space left on device")

    def nothing(self, action, conn, path):
        return action()

    # --- where steps are counted

    def __enter__(self) -> Faults:
        faults, original = self, {
            "execute": psycopg.Cursor.execute, "row": psycopg.Copy.write_row, "commit": Transaction.__exit__, "fsync": os.fsync,
            "open": Path.open, "rename": Path.rename, "unlink": Path.unlink, "mkdir": Path.mkdir, "read": Path.read_bytes}

        def execute(cursor, query, *args, **kwargs):
            words = str(query).split()
            outside_transaction = cursor.connection.info.transaction_status == TransactionStatus.IDLE
            return faults.step(f"sql: {' '.join(words[:3])}", lambda: original["execute"](cursor, query, *args, **kwargs), cursor.connection,
                               durable=outside_transaction and words[0] != "SELECT")

        def write_row(copy, row):
            return faults.step("sql: copy row", lambda: original["row"](copy, row), copy.connection)

        def commit(transaction, *exc):
            if exc[0]:
                return original["commit"](transaction, *exc)
            return faults.step("sql: commit", lambda: original["commit"](transaction, *exc), transaction.connection, durable=True)

        def open_file(path, mode="r", *args, **kwargs):
            creates = bool(set(mode) & set("xwa"))
            if creates:
                faults.partial = path
            return faults.step("file: create" if creates else "file: open", lambda: original["open"](path, mode, *args, **kwargs), path=path, durable=creates)

        def of_path(name):
            return lambda path, *args, **kwargs: faults.step(f"file: {name}", lambda: original[name](path, *args, **kwargs), path=path, durable=name != "read")

        self._patches = [
            patch.object(psycopg.Cursor, "execute", execute), patch.object(psycopg.Copy, "write_row", write_row),
            patch.object(Transaction, "__exit__", commit), patch.object(Path, "open", open_file),
            patch.object(os, "fsync", lambda fd: faults.step("file: fsync", lambda: original["fsync"](fd), path=faults.partial, durable=True)),
            *(patch.object(Path, attribute, of_path(name)) for name, attribute in
              {"rename": "rename", "unlink": "unlink", "mkdir": "mkdir", "read": "read_bytes"}.items()),
        ]
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc) -> None:
        for p in self._patches:
            p.stop()


def terminate(conn: psycopg.Connection, settings: Settings) -> None:
    """End the server side of a connection and wait until it is gone."""
    # The number of a session means something else on another server.
    assert conn.info.port == settings.db_port
    with connect(settings, Role.ADMIN, dbname="postgres", autocommit=True) as admin:
        assert admin.execute("SELECT pg_terminate_backend(%s, 5000)", (conn.info.backend_pid,)).fetchone() == (True,)


def run_flow(flow: str, database: str, root: Path, file: Path, faults: Faults | None = None) -> object:
    """Run what the command line runs, from the moment the lock is held."""
    settings = get_settings().model_copy(update={"db_name": database})
    ledger.code_version()  # cached; outside a Git checkout it reads a file, which must not count as a step of the first run only
    with ingest.pipeline_connection(settings) as conn, faults or Faults("nothing"):
        return flows.import_csv(conn, root, SOURCE, file) if flow == "import" else flows.recover_batches(conn, root)


if __name__ == "__main__":
    mode, at, flow, database, root, file = sys.argv[1:]
    print("ready", flush=True)
    run_flow(flow, database, Path(root), Path(file), Faults(mode, int(at)))
