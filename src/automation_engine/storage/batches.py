"""Batch rows and their states. Every change names the state it expects, so a surprise is an error, not an overwrite."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

import psycopg
from psycopg.rows import class_row

from automation_engine.core.errors import EngineError
from automation_engine.storage.bronze import BatchMetadata, StoredFile


@dataclass(frozen=True)
class Batch:
    """The parts of a batch row that ingestion and recovery need."""

    batch_id: int
    batch_key: UUID
    job_source_id: int
    source_key: str
    attempt: int
    status: str
    started_at: datetime
    bronze_path: str | None
    bronze_sha256: str | None
    records_fetched: int | None


_SELECT = """
SELECT b.batch_id, b.batch_key, b.job_source_id, s.source_key, b.attempt, b.status, b.started_at,
       b.bronze_path, b.bronze_sha256, b.records_fetched
FROM ingestion_batches b JOIN job_sources s USING (job_source_id)"""


def find(conn: psycopg.Connection, batch_id: int, *, lock: bool = False) -> Batch:
    """Return one batch, optionally locking its row until the transaction ends."""
    query = f"{_SELECT} WHERE b.batch_id = %s" + (" FOR UPDATE OF b" if lock else "")
    batch = conn.cursor(row_factory=class_row(Batch)).execute(query, (batch_id,)).fetchone()
    if batch is None:
        raise EngineError(f"Batch {batch_id} does not exist")
    return batch


def find_all(conn: psycopg.Connection) -> list[Batch]:
    """Return every batch in collection order."""
    return conn.cursor(row_factory=class_row(Batch)).execute(f"{_SELECT} ORDER BY b.started_at, b.batch_id").fetchall()


def find_stored(conn: psycopg.Connection) -> list[Batch]:
    """Return the batches that wait for loading, in collection order."""
    query = f"{_SELECT} WHERE b.status = 'stored' ORDER BY b.started_at, b.batch_id"
    return conn.cursor(row_factory=class_row(Batch)).execute(query).fetchall()


def last_payload(conn: psycopg.Connection, job_source_id: int) -> tuple[str, datetime] | None:
    """Return hash and time of the newest response kept for a source."""
    return conn.execute(
        """SELECT payload_sha256, started_at FROM ingestion_batches
           WHERE job_source_id = %s AND status IN ('stored', 'loaded') ORDER BY started_at DESC LIMIT 1""",
        (job_source_id,),
    ).fetchone()


def open_batch(conn: psycopg.Connection, run_id: int, job_source_id: int, attempt: int) -> Batch:
    """Register an attempt before collecting anything. The database refuses it without a current approval."""
    row = conn.execute(
        "INSERT INTO ingestion_batches (run_id, job_source_id, attempt) VALUES (%s, %s, %s) RETURNING batch_id",
        (run_id, job_source_id, attempt),
    ).fetchone()
    assert row is not None  # noqa: S101 - narrows the type; RETURNING always gives a row
    return find(conn, row[0])


def mark_stored(conn: psycopg.Connection, batch_id: int, metadata: BatchMetadata, file: StoredFile) -> None:
    """Record that the file is durable. From here on the batch can always be loaded."""
    changed = conn.execute(
        """UPDATE ingestion_batches SET status = 'stored', finished_at = now(), etag = %s, payload_sha256 = %s,
               payload_bytes = %s, is_complete = %s, records_fetched = %s, bronze_path = %s, bronze_sha256 = %s
           WHERE batch_id = %s AND status = 'running'""",
        (
            metadata.etag, metadata.payload_sha256, metadata.payload_bytes, metadata.is_complete, metadata.records,
            file.path, file.sha256, batch_id,
        ),
    ).rowcount  # fmt: skip
    _expect_one(changed, batch_id, "running")


def mark_not_modified(conn: psycopg.Connection, batch_id: int, sha256: str, size_bytes: int, complete: bool) -> None:
    """Record that the source sent the same content as last time."""
    changed = conn.execute(
        """UPDATE ingestion_batches SET status = 'not_modified', finished_at = now(), payload_sha256 = %s,
               payload_bytes = %s, is_complete = %s WHERE batch_id = %s AND status = 'running'""",
        (sha256, size_bytes, complete, batch_id),
    ).rowcount
    _expect_one(changed, batch_id, "running")


def mark_failed(conn: psycopg.Connection, batch_id: int, error_class: str, message: str) -> bool:
    """Fail a running batch. A batch whose file is stored is left alone, because its data is safe."""
    changed = conn.execute(
        """UPDATE ingestion_batches SET status = 'failed', finished_at = now(), error_class = %s, error_message = %s
           WHERE batch_id = %s AND status = 'running'""",
        (error_class, message, batch_id),
    ).rowcount
    return changed == 1


def mark_loaded(conn: psycopg.Connection, batch_id: int, accepted: int, rejected: int) -> None:
    """Finish a batch, inside the transaction that loads it."""
    changed = conn.execute(
        """UPDATE ingestion_batches SET status = 'loaded', loaded_at = now(), records_accepted = %s,
               records_rejected = %s WHERE batch_id = %s AND status = 'stored'""",
        (accepted, rejected, batch_id),
    ).rowcount
    _expect_one(changed, batch_id, "stored")


def abandon(conn: psycopg.Connection, batch_key: UUID, reason: str) -> None:
    """Give up a stored batch whose file is lost, so that later batches of the source can load."""
    changed = conn.execute(
        """UPDATE ingestion_batches SET status = 'failed', is_complete = false,
               error_class = 'Abandoned', error_message = %s
           WHERE batch_key = %s AND status = 'stored'""",
        (reason, batch_key),
    ).rowcount
    if changed != 1:
        raise EngineError(f"Batch {batch_key} is not waiting to be loaded, so there is nothing to abandon")


def recreate(
    conn: psycopg.Connection, run_id: int, job_source_id: int, metadata: BatchMetadata, file: StoredFile
) -> None:
    """Insert the row of a batch that only its file remembers."""
    conn.execute(
        """INSERT INTO ingestion_batches (batch_key, run_id, job_source_id, attempt, status, started_at, finished_at,
               recovered_at, etag, payload_sha256, payload_bytes, is_complete, records_fetched, bronze_path,
               bronze_sha256)
           VALUES (%s, %s, %s, %s, 'stored', %s, now(), now(), %s, %s, %s, %s, %s, %s, %s)""",
        (
            metadata.batch_key, run_id, job_source_id, metadata.attempt, metadata.collected_at, metadata.etag,
            metadata.payload_sha256, metadata.payload_bytes, metadata.is_complete, metadata.records,
            file.path, file.sha256,
        ),
    )  # fmt: skip


def _expect_one(changed: int, batch_id: int, status: str) -> None:
    if changed != 1:
        raise EngineError(f"Batch {batch_id} is no longer {status}. Run `engine batch recover`")
