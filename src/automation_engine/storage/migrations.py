"""Run Alembic migrations written as plain SQL files."""

from __future__ import annotations

from alembic import command, op
from alembic.config import Config
from alembic.script import ScriptDirectory

from automation_engine.core.errors import EngineError
from automation_engine.core.settings import PROJECT_ROOT, Settings
from automation_engine.storage.database import Role, connect, connection_string


def alembic_config(settings: Settings, dbname: str | None = None) -> Config:
    """Return the Alembic configuration bound to one database, using the owner role."""
    config = Config(toml_file=PROJECT_ROOT / "pyproject.toml")
    config.attributes["conninfo"] = connection_string(settings, Role.OWNER, dbname)
    return config


def expected_revision() -> str:
    """Return the newest revision in the migrations folder."""
    head = ScriptDirectory.from_config(Config(toml_file=PROJECT_ROOT / "pyproject.toml")).get_current_head()
    if head is None:
        raise EngineError("No migrations found")
    return head


def migrate(settings: Settings, dbname: str | None = None, wait_seconds: float = 0) -> None:
    """Upgrade a database to the newest revision."""
    connect(settings, Role.OWNER, dbname=dbname, wait_seconds=wait_seconds).close()
    command.upgrade(alembic_config(settings, dbname), "head")


def run_sql(filename: str) -> None:
    """Execute a file from migrations/sql inside the migration's transaction."""
    text = (PROJECT_ROOT / "migrations" / "sql" / filename).read_text(encoding="utf-8")
    # The driver connection accepts several statements at once and leaves % alone, unlike op.execute().
    driver = op.get_bind().connection.driver_connection
    if driver is None:
        raise EngineError("Migrations need a live connection; offline mode is not supported")
    driver.execute(text)
