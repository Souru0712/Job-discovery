"""Command line entry point."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

import typer

from automation_engine.core.config import CONFIG_FILES, load_config
from automation_engine.core.errors import EngineError, describe_error
from automation_engine.core.logs import configure_logging
from automation_engine.core.settings import Settings, get_settings
from automation_engine.storage.bootstrap import bootstrap
from automation_engine.storage.database import check_database
from automation_engine.storage.migrations import expected_revision, migrate

logger = logging.getLogger(__name__)

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False, help="Personal Automation Engine")
db_app = typer.Typer(no_args_is_help=True, help="Database setup and checks")
config_app = typer.Typer(no_args_is_help=True, help="Configuration files")
app.add_typer(db_app, name="db")
app.add_typer(config_app, name="config")

Wait = Annotated[float, typer.Option(help="Seconds to wait for a starting server")]


@contextmanager
def _command(name: str) -> Iterator[Settings]:
    """Load settings, configure logging, and turn any failure into a logged message and exit code 1."""
    try:
        settings = get_settings()
    except EngineError as error:
        typer.secho(str(error), fg="red", err=True)
        raise typer.Exit(1) from None
    configure_logging(settings.log_dir, settings.log_level, settings.log_retention_days, settings.secret_values())
    try:
        yield settings
    except typer.Exit:
        raise
    except EngineError as error:
        logger.error("command failed", extra={"command": name, "reason": describe_error(error)})
        raise typer.Exit(1) from None
    except Exception:
        logger.exception("command failed unexpectedly", extra={"command": name})
        raise typer.Exit(1) from None


@db_app.command("bootstrap")
def db_bootstrap() -> None:
    """Create the logins and the database, or apply changed passwords."""
    with _command("db bootstrap") as settings:
        created = bootstrap(settings)
        typer.echo(f"Created: {', '.join(created)}" if created else "Already set up; passwords applied")


@db_app.command("migrate")
def db_migrate(wait: Wait = 0) -> None:
    """Upgrade the schema to the newest revision."""
    with _command("db migrate") as settings:
        migrate(settings, wait_seconds=wait)
        logger.info("schema migrated", extra={"revision": expected_revision()})


@db_app.command("check")
def db_check(wait: Wait = 0) -> None:
    """Verify connection, schema revision and privileges."""
    with _command("db check") as settings:
        status = check_database(settings, expected_revision(), wait)
        typer.echo(
            f"PostgreSQL {status.server_version}, revision {status.revision}, round trip {status.round_trip_ms:.1f} ms"
        )
        if status.problems:
            raise EngineError("; ".join(status.problems))


@config_app.command("check")
def config_check() -> None:
    """Validate every configuration file without printing its content."""
    with _command("config check") as settings:
        for name in CONFIG_FILES:
            loaded = load_config(settings.config_dir, name)
            typer.echo(
                f"{loaded.path.name}: valid, {loaded.content_hash[:12]}{' (sample data)' if loaded.is_sample else ''}"
            )
