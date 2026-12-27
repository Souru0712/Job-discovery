"""Settle what interrupted runs left behind, then load what is waiting. Safe to repeat and to interrupt.

Each case is one row of the table in ADR-011. Nothing that could hold data is deleted: only partial files that fail
their own hash, or that belong to a batch already recorded as failed.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

import psycopg

from automation_engine.core.errors import EngineError
from automation_engine.monitoring import ledger
from automation_engine.storage import batches, bronze, sources
from automation_engine.storage.batches import Batch
from automation_engine.storage.bronze import FoundFile
from automation_engine.workflows.job_search import ingest

logger = logging.getLogger(__name__)


@dataclass
class RecoveryReport:
    """What recovery did, and what it could not settle without a person."""

    interrupted_runs: int = 0
    registered: int = 0  # file was complete, its batch still said running
    failed: int = 0  # interrupted before a complete file existed
    recreated: int = 0  # file whose batch the database does not know
    loaded: int = 0
    problems: list[str] = field(default_factory=list)

    @property
    def did_something(self) -> bool:
        """Tell whether anything had to be repaired."""
        return bool(self.interrupted_runs or self.registered or self.failed or self.recreated or self.loaded)


def recover(conn: psycopg.Connection, root: Path, run_id: int) -> RecoveryReport:
    """Bring files and batch rows back together. The caller holds the pipeline lock."""
    report = RecoveryReport(interrupted_runs=ledger.close_interrupted(conn, run_id))
    with ledger.task(conn, run_id, "recover"):
        found, foreign = bronze.scan(root)
        report.problems += [f"{path.name} does not follow the naming of Bronze files" for path in foreign]
        files: dict[UUID, list[FoundFile]] = defaultdict(list)
        for file in found:
            files[file.batch_key].append(file)

        for batch in batches.find_all(conn):
            _settle(conn, root, batch, files.pop(batch.batch_key, []), report)
        for unknown in files.values():
            _recreate(conn, root, run_id, unknown, report)
    _load_waiting(conn, root, run_id, report)
    for problem in report.problems:
        logger.error("recovery needs attention", extra={"problem": problem})
    return report


def _settle(conn: psycopg.Connection, root: Path, batch: Batch, files: list[FoundFile], report: RecoveryReport) -> None:
    final = next((f.path for f in files if not f.is_partial), None)
    partial = next((f.path for f in files if f.is_partial), None)

    if batch.status == "running":
        if path := _complete(final, partial):
            metadata, stored = bronze.describe(root, path)
            batches.mark_stored(conn, batch.batch_id, metadata, stored)
            report.registered += 1
            return
        batches.mark_failed(conn, batch.batch_id, "Interrupted", "The run stopped before the response was stored")
        report.failed += 1
        if final:
            report.problems.append(f"{final.name} is damaged and was never registered. Collect the source again")
    elif batch.status in ("stored", "loaded"):
        # The rename can be lost in a power failure although the database already recorded it.
        if final is None and not _complete(None, partial):
            alternative = ", or give it up with `engine batch abandon`" if batch.status == "stored" else ""
            report.problems.append(
                f"The file of batch {batch.batch_key} ({batch.source_key}, {batch.status}) is missing. "
                f"Restore it from a backup{alternative}"
            )
        return
    elif final and batch.bronze_path is None:
        # Only possible when a run lost its lock but kept writing. The data was collected, so the file is not deleted.
        report.problems.append(
            f"{final.name} exists, but its batch is {batch.status} and its data is not loaded. Collect the source "
            "again, then move the file out of the Bronze folder"
        )
    if partial:
        bronze.discard(partial)


def _complete(final: Path | None, partial: Path | None) -> Path | None:
    """Return an undamaged file, giving a complete partial one its final name first."""
    if final:
        return final if bronze.is_intact(final) else None
    if partial and bronze.is_intact(partial):
        return bronze.finish(partial)
    return None


def _recreate(
    conn: psycopg.Connection, root: Path, run_id: int, files: list[FoundFile], report: RecoveryReport
) -> None:
    """Rebuild the row of a batch that is newer than the restored database."""
    final = next((f.path for f in files if not f.is_partial), None)
    partial = next((f.path for f in files if f.is_partial), None)
    name = (final or files[0].path).name
    try:
        path = _complete(final, partial)
        if path is None:
            raise EngineError("it is incomplete or damaged")
        metadata, stored = bronze.describe(root, path)
        source = sources.find(conn, metadata.source_key)
        batches.recreate(conn, run_id, source.job_source_id, metadata, stored)
        report.recreated += 1
    except (EngineError, psycopg.errors.CheckViolation) as error:
        report.problems.append(f"{name} belongs to a batch the database does not know: {ledger.safe_message(error)}")


def _load_waiting(conn: psycopg.Connection, root: Path, run_id: int, report: RecoveryReport) -> None:
    """Load stored batches in order. A batch that fails holds back later ones of its source, but not other sources."""
    blocked: dict[str, int] = {}
    for batch in batches.find_stored(conn):
        if batch.source_key in blocked:
            blocked[batch.source_key] += 1
            continue
        try:
            ingest.load(conn, root, run_id, batch)
            report.loaded += 1
        except Exception as error:
            if conn.closed:
                raise
            logger.exception("batch could not be loaded", extra={"batch_key": batch.batch_key})
            report.problems.append(
                f"Batch {batch.batch_key} ({batch.source_key}) is stored but not loaded: {ledger.safe_message(error)}"
            )
            blocked[batch.source_key] = 0
    report.problems += [f"{n} later batch(es) of {key} wait for it" for key, n in blocked.items() if n]


def verify(conn: psycopg.Connection, root: Path) -> tuple[int, list[str]]:
    """Compare every file with its row, including the full hash. Changes nothing."""
    problems = []
    found, foreign = bronze.scan(root)
    files = {file.path.relative_to(root).as_posix(): file for file in found}
    known = [batch for batch in batches.find_all(conn) if batch.bronze_path and batch.status in ("stored", "loaded")]
    for batch in known:
        files.pop(batch.bronze_path or "", None)
        try:
            metadata, records = bronze.read(root, batch.bronze_path or "", batch.bronze_sha256 or "")
            if metadata.batch_key != batch.batch_key or len(records) != batch.records_fetched:
                raise EngineError(f"File and row of batch {batch.batch_key} disagree")
        except EngineError as error:
            problems.append(str(error))
    problems += [f"{path.name} is not in use by any batch" for path in [*foreign, *(f.path for f in files.values())]]
    problems += [f"Batch {b.batch_key} ({b.source_key}) is waiting to be loaded" for b in known if b.status == "stored"]
    return len(known), problems
