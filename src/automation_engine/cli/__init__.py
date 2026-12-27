"""Command line entry point."""

from __future__ import annotations

import typer

from automation_engine.cli import backup, configuration, database, ingestion, sources

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False, help="Personal Automation Engine")
app.add_typer(database.app, name="db")
app.add_typer(configuration.app, name="config")
app.add_typer(sources.app, name="source")
app.add_typer(ingestion.import_app, name="import")
app.add_typer(ingestion.batch_app, name="batch")
app.add_typer(backup.app, name="backup")
