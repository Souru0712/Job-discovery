"""engine config: configuration files."""

from __future__ import annotations

import typer

from automation_engine.cli.common import command
from automation_engine.core.config import CONFIG_FILES, load_config

app = typer.Typer(no_args_is_help=True, help="Configuration files")


@app.callback()
def _group() -> None:
    """Keep `check` a subcommand although it is the only one."""


@app.command("check")
def config_check() -> None:
    """Validate every configuration file without printing its content."""
    with command("config check") as settings:
        for name in CONFIG_FILES:
            loaded = load_config(settings.config_dir, name)
            typer.echo(
                f"{loaded.path.name}: valid, {loaded.content_hash[:12]}{' (sample data)' if loaded.is_sample else ''}"
            )
