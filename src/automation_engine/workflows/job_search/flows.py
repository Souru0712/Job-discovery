"""Complete runs, as the command line starts them and a scheduler will."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import psycopg

from automation_engine.core.errors import EngineError
from automation_engine.ingestion.csv_file import collect_csv
from automation_engine.monitoring.ledger import pipeline_run
from automation_engine.storage import sources
from automation_engine.workflows.job_search import ingest, recovery


@dataclass(frozen=True)
class ImportResult:
    """Outcome of one import. loaded is None when the file is unchanged since the last import."""

    recovered: recovery.RecoveryReport
    loaded: ingest.LoadResult | None


def import_csv(conn: psycopg.Connection, root: Path, source_key: str, file: Path) -> ImportResult:
    """Recover, collect the file into Bronze, and load it."""
    with pipeline_run(conn, "import_csv") as run_id:
        source = sources.find(conn, source_key)
        if source.source_type != "csv":
            raise EngineError(f"{source_key} is not a CSV source")
        report = recovery.recover(conn, root, run_id)
        batch = ingest.store(conn, root, source, run_id, lambda: collect_csv(file))
        result = ingest.load(conn, root, run_id, batch) if batch.status == "stored" else None
        return ImportResult(report, result)


def recover_batches(conn: psycopg.Connection, root: Path) -> recovery.RecoveryReport:
    """Only recover."""
    with pipeline_run(conn, "recover_batches") as run_id:
        return recovery.recover(conn, root, run_id)
