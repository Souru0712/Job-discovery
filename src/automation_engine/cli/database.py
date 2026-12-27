"""engine db: setup and checks."""

from __future__ import annotations

import logging
from typing import Annotated

import typer

from automation_engine.cli.common import command
from automation_engine.core.errors import EngineError
from automation_engine.storage.bootstrap import bootstrap
from automation_engine.storage.database import check_database
from automation_engine.storage.migrations import expected_revision, migrate

logger = logging.getLogger(__name__)
app = typer.Typer(no_args_is_help=True, help="Database setup and checks")

Wait = Annotated[float, typer.Option(help="Seconds to wait for a starting server")]


@app.command("bootstrap")
def db_bootstrap() -> None:
    """Create the logins and the database, or apply changed passwords."""
    with command("db bootstrap") as settings:
        created = bootstrap(settings)
        typer.echo(f"Created: {', '.join(created)}" if created else "Already set up; passwords applied")


@app.command("migrate")
def db_migrate(wait: Wait = 0) -> None:
    """Upgrade the schema to the newest revision."""
    with command("db migrate") as settings:
        migrate(settings, wait_seconds=wait)
        logger.info("schema migrated", extra={"revision": expected_revision()})


@app.command("check")
def db_check(wait: Wait = 0) -> None:
    """Verify connection, schema revision and privileges."""
    with command("db check") as settings:
        status = check_database(settings, expected_revision(), wait)
        typer.echo(
            f"PostgreSQL {status.server_version}, revision {status.revision}, round trip {status.round_trip_ms:.1f} ms"
        )
        if status.problems:
            raise EngineError("; ".join(status.problems))
