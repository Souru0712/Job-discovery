"""Collect one source into Bronze, then load it into PostgreSQL.

The order of the steps is the safety mechanism, see ADR-011: register the batch, write the file, record the file, load.
Stopping after any of them leaves a state that recovery.py recognizes.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

import psycopg

from automation_engine.core.errors import EngineError
from automation_engine.core.logs import log_context
from automation_engine.core.settings import Settings
from automation_engine.ingestion.payload import Payload
from automation_engine.monitoring import ledger
from automation_engine.processing.listings import Reject, normalize_batch, normalize_csv
from automation_engine.storage import batches, bronze, silver
from automation_engine.storage.batches import Batch
from automation_engine.storage.database import Role, connect
from automation_engine.storage.sources import Source

logger = logging.getLogger(__name__)

RETRY_DELAYS = (0.5, 2.0)  # seconds before the second and third attempt
LOCK_WAIT_SECONDS = 5  # a killed process gives up its lock within about a second
NORMALIZERS = {"csv": normalize_csv}


@dataclass(frozen=True)
class LoadResult:
    """What loading one batch did, and the reasons for the records it refused."""

    counts: silver.LoadCounts
    rejects: Sequence[Reject]


@contextmanager
def pipeline_connection(settings: Settings) -> Iterator[psycopg.Connection]:
    """Connect as the only active run.

    The lock belongs to the connection, so PostgreSQL releases it when the process dies. Whoever holds it knows that
    every batch still marked running was interrupted, because its owner cannot be alive.
    """
    with connect(settings, Role.APP, autocommit=True) as conn:
        # Without the check, a statement of a killed process runs to its end and keeps the lock until then.
        conn.execute("SET client_connection_check_interval = '1s'")
        conn.execute("SELECT set_config('lock_timeout', %s, false)", (f"{LOCK_WAIT_SECONDS}s",))
        try:
            conn.execute("SELECT pg_advisory_lock(hashtext('automation_engine.pipeline'))")
        except psycopg.errors.LockNotAvailable:
            raise EngineError("Another import or recovery is running. Try again when it has finished") from None
        conn.execute("RESET lock_timeout")
        yield conn


def store(
    conn: psycopg.Connection,
    root: Path,
    source: Source,
    run_id: int,
    collect: Callable[[], Payload],
    delays: Sequence[float] = RETRY_DELAYS,
) -> Batch:
    """Collect a source and keep the response in Bronze, retrying after errors that may pass."""
    for attempt in range(1, len(delays) + 2):
        try:
            return _store_once(conn, root, source, run_id, attempt, collect)
        except OSError as error:
            if attempt > len(delays) or isinstance(error, FileNotFoundError):
                raise
            logger.warning(
                "attempt failed, retrying",
                extra={"source_key": source.source_key, "attempt": attempt, "reason": ledger.safe_message(error)},
            )
            time.sleep(delays[attempt - 1])
    raise AssertionError("unreachable")


def _store_once(
    conn: psycopg.Connection, root: Path, source: Source, run_id: int, attempt: int, collect: Callable[[], Payload]
) -> Batch:
    if source.obstacle:
        raise EngineError(f"Source {source.source_key} may not be collected: {source.obstacle}")
    previous = batches.last_payload(conn, source.job_source_id)
    with ledger.task(conn, run_id, "store", source.source_key, attempt) as counts:
        batch = batches.open_batch(conn, run_id, source.job_source_id, attempt)
        with log_context(batch_key=batch.batch_key):
            try:
                if previous and batch.started_at <= previous[1]:
                    # Batches load in the order of this time. A clock that went back would create a new "older" one.
                    raise EngineError("The database clock is behind the previous batch of this source. Try again later")
                payload = collect()
                unchanged = previous is not None and previous[0] == payload.sha256
                if not unchanged:
                    metadata = _describe(batch, payload)
                    file = bronze.write(root, metadata, payload)
            except Exception as error:
                # Nothing is durable, or the write has cleaned up. A killed process never gets here; recovery does this.
                with _keep_original_error():
                    batches.mark_failed(conn, batch.batch_id, type(error).__name__, ledger.safe_message(error))
                raise
            counts.rows_in = counts.rows_out = len(payload.records)
            # From here on the file is the truth. An error must not fail the batch, because recovery can finish it.
            if unchanged:
                batches.mark_not_modified(conn, batch.batch_id, payload.sha256, payload.size_bytes, payload.is_complete)
            else:
                batches.mark_stored(conn, batch.batch_id, metadata, file)
            stored = batches.find(conn, batch.batch_id)
            logger.info("batch collected", extra={"status": stored.status, "records": len(payload.records)})
            return stored


def _describe(batch: Batch, payload: Payload) -> bronze.BatchMetadata:
    return bronze.BatchMetadata(
        batch_key=batch.batch_key,
        source_key=batch.source_key,
        attempt=batch.attempt,
        collected_at=batch.started_at,
        payload_sha256=payload.sha256,
        payload_bytes=payload.size_bytes,
        etag=payload.etag,
        is_complete=payload.is_complete,
        records=len(payload.records),
    )


@contextmanager
def _keep_original_error() -> Iterator[None]:
    try:
        yield
    except psycopg.OperationalError as error:
        logger.warning("batch state not updated; recovery will do it", extra={"reason": ledger.safe_message(error)})


def load(conn: psycopg.Connection, root: Path, run_id: int, batch: Batch) -> LoadResult:
    """Load one stored batch from its file, all or nothing."""
    with log_context(batch_key=batch.batch_key), ledger.task(conn, run_id, "load", str(batch.batch_key)) as counts:
        if batch.bronze_path is None or batch.bronze_sha256 is None:
            raise EngineError(f"Batch {batch.batch_key} is {batch.status} and has no file to load")
        # Everything slow happens before the transaction, which PostgreSQL would end if it stayed idle for too long.
        metadata, records = bronze.read(root, batch.bronze_path, batch.bronze_sha256)
        if metadata.batch_key != batch.batch_key or len(records) != batch.records_fetched:
            raise bronze.DamagedFileError(f"The Bronze file of batch {batch.batch_key} belongs to another batch")
        accepted, rejects = normalize_batch(records, NORMALIZERS[batch.source_key.split(":", 1)[0]])
        with conn.transaction():
            current = batches.find(conn, batch.batch_id, lock=True)
            if current.status != "stored":
                raise EngineError(f"Batch {batch.batch_key} is {current.status}, not waiting to be loaded")
            _require_turn(conn, current)
            loaded = silver.load(conn, current, accepted, rejects)
            batches.mark_loaded(conn, current.batch_id, loaded.accepted, loaded.rejected)
        counts.rows_in, counts.rows_out, counts.rows_rejected = len(records), loaded.accepted, loaded.rejected
        logger.info("batch loaded", extra=asdict(loaded))
        return LoadResult(loaded, rejects)


def _require_turn(conn: psycopg.Connection, batch: Batch) -> None:
    """Refuse to load out of order, because an older batch would overwrite newer values."""
    row = conn.execute(
        """SELECT count(*) FILTER (WHERE status = 'stored' AND (started_at, batch_id) < (%(at)s, %(id)s)),
                  count(*) FILTER (WHERE status = 'loaded' AND (started_at, batch_id) > (%(at)s, %(id)s))
           FROM ingestion_batches WHERE job_source_id = %(source)s""",
        {"at": batch.started_at, "id": batch.batch_id, "source": batch.job_source_id},
    ).fetchone()
    assert row is not None  # noqa: S101 - narrows the type; an aggregate always returns a row
    waiting, newer = row
    if waiting:
        raise EngineError(f"{waiting} earlier batch(es) of {batch.source_key} must be loaded first")
    if newer:
        raise EngineError(f"A newer batch of {batch.source_key} is loaded already; loading this one would undo it")
