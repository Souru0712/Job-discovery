"""engine import and engine batch: bring data in, and settle interrupted runs."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated
from uuid import UUID

import psycopg
import typer

from automation_engine.cli.common import command
from automation_engine.core.errors import EngineError
from automation_engine.core.settings import Settings
from automation_engine.storage import batches
from automation_engine.storage.database import check_database, connect
from automation_engine.storage.migrations import expected_revision
from automation_engine.workflows.job_search import flows, ingest, recovery

import_app = typer.Typer(no_args_is_help=True, help="Import jobs")
batch_app = typer.Typer(no_args_is_help=True, help="Batches and recovery")


@import_app.callback()
def _group() -> None:
    """Keep `csv` a subcommand although it is the only one."""


@contextmanager
def _pipeline(name: str) -> Iterator[tuple[Settings, psycopg.Connection]]:
    with command(name) as settings:
        # Checked first, because a missing migration would otherwise show up halfway through a run.
        if problems := check_database(settings, expected_revision()).problems:
            raise EngineError("; ".join(problems))
        with ingest.pipeline_connection(settings) as conn:
            yield settings, conn


@import_app.command("csv")
def import_csv(
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help="UTF-8 file, see docs/csv_import.md")],
    source_key: Annotated[str, typer.Option("--source", help="Registered CSV source")] = "csv:manual",
) -> None:
    """Import jobs from a CSV file. Importing the same file again changes nothing."""
    with _pipeline("import csv") as (settings, conn):
        result = flows.import_csv(conn, settings.data_dir, source_key, file)
        _show(result.recovered)
        if result.loaded is None:
            typer.echo("Unchanged since the last import; nothing to do")
        else:
            c = result.loaded.counts
            typer.echo(
                f"{c.accepted + c.rejected} records: {c.new} new, {c.changed} changed, {c.unchanged} unchanged, "
                f"{c.rejected} rejected"
            )
            for reject in result.loaded.rejects:
                number = int(reject.bronze_record_id.rsplit(":", 1)[1]) + 1
                typer.secho(f"  record {number}: {reject.error_message}", fg="yellow")
        if result.recovered.problems:
            raise typer.Exit(1)


@batch_app.command("recover")
def recover() -> None:
    """Settle interrupted runs and load what is waiting. Every import does this first."""
    with _pipeline("batch recover") as (settings, conn):
        report = flows.recover_batches(conn, settings.data_dir)
        _show(report)
        if not report.did_something and not report.problems:
            typer.echo("Nothing to recover")
        if report.problems:
            raise typer.Exit(1)


def _show(report: recovery.RecoveryReport) -> None:
    if report.did_something:
        typer.echo(
            f"Recovered: {report.registered} file(s) registered, {report.recreated} batch row(s) recreated, "
            f"{report.loaded} batch(es) loaded, {report.failed} incomplete batch(es) marked failed"
        )
    # The problems themselves are logged, which also shows them on the console.


@batch_app.command("verify")
def verify() -> None:
    """Check every Bronze file against the database, including its hash. Changes nothing."""
    with _pipeline("batch verify") as (settings, conn):
        checked, problems = recovery.verify(conn, settings.data_dir)
        typer.echo(f"{checked} batch(es) checked, {len(problems)} problem(s)")
        for problem in problems:
            typer.secho(f"  {problem}", fg="red")
        if problems:
            raise typer.Exit(1)


@batch_app.command("list")
def list_batches(limit: Annotated[int, typer.Option(min=1, help="Newest batches to show")] = 20) -> None:
    """Show the newest batches."""
    with command("batch list") as settings, connect(settings, autocommit=True) as conn:
        for batch in batches.find_all(conn)[-limit:]:
            records = "-" if batch.records_fetched is None else batch.records_fetched
            typer.echo(
                f"{batch.started_at:%Y-%m-%d %H:%M:%S}  {batch.batch_key}  {batch.source_key}  "
                f"attempt {batch.attempt}  {batch.status}  {records} records"
            )


@batch_app.command("abandon")
def abandon(batch_key: UUID, reason: Annotated[str, typer.Option(prompt="Why is the file lost?")]) -> None:
    """Give up a stored batch whose file is lost for good, so that later batches of its source can load."""
    with _pipeline("batch abandon") as (_, conn):
        batches.abandon(conn, batch_key, reason)
        typer.echo(f"{batch_key}: abandoned. Its records are lost unless the source still has them")
