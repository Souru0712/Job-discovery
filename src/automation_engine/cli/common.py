"""What every command needs: settings, logging and one way to fail."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

import typer

from automation_engine.core.errors import EngineError, describe_error
from automation_engine.core.logs import configure_logging
from automation_engine.core.settings import Settings, get_settings

logger = logging.getLogger(__name__)


@contextmanager
def command(name: str) -> Iterator[Settings]:
    """Load settings, configure logging, and turn any failure into a logged message and exit code 1."""
    try:
        settings = get_settings()
    except EngineError as error:
        typer.secho(str(error), fg="red", err=True)
        raise typer.Exit(1) from None
    configure_logging(settings.log_dir, settings.log_level, settings.log_retention_days, settings.secret_values())
    try:
        yield settings
    except (typer.Exit, typer.Abort):
        raise
    except EngineError as error:
        logger.error("command failed", extra={"command": name, "reason": describe_error(error)})
        raise typer.Exit(1) from None
    except Exception:
        logger.exception("command failed unexpectedly", extra={"command": name})
        raise typer.Exit(1) from None
