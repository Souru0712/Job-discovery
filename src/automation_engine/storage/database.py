"""PostgreSQL connections, one login per responsibility."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from enum import StrEnum

import psycopg
from psycopg import conninfo

from automation_engine.core.errors import ConfigurationError, DatabaseUnavailableError, describe_error
from automation_engine.core.settings import Settings

logger = logging.getLogger(__name__)


class Role(StrEnum):
    """Database logins, from most to least privileged."""

    ADMIN = "postgres"  # bootstrap and test databases only
    OWNER = "engine_owner"  # migrations
    APP = "engine_app"  # pipeline and command line
    READER = "engine_reader"  # reports


def connection_string(settings: Settings, role: Role, dbname: str | None = None) -> str:
    """Build the libpq connection string of a role."""
    field = f"db_{role.name.lower()}_password"
    password = getattr(settings, field)
    if password is None:
        raise ConfigurationError(
            f"ENGINE_{field.upper()} is not set, and connecting as {role} needs it. See .env.example"
        )
    limit = settings.db_statement_timeout_seconds * 1000
    return conninfo.make_conninfo(
        host=settings.db_host,
        port=settings.db_port,
        dbname=dbname or settings.db_name,
        user=role.value,
        password=password.get_secret_value(),
        connect_timeout=settings.db_connect_timeout_seconds,
        application_name=f"automation_engine:{role.name.lower()}",
        options=f"-c timezone=UTC -c statement_timeout={limit} -c idle_in_transaction_session_timeout={limit}",
    )


def connect(
    settings: Settings,
    role: Role = Role.APP,
    *,
    dbname: str | None = None,
    autocommit: bool = False,
    wait_seconds: float = 0,
) -> psycopg.Connection:
    """Connect as a role, retrying for up to wait_seconds while the server is starting."""
    target = connection_string(settings, role, dbname)
    deadline = time.monotonic() + wait_seconds
    delay = 0.25
    while True:
        try:
            return psycopg.connect(target, autocommit=autocommit)
        except psycopg.OperationalError as error:
            reason = describe_error(error)
            if _is_permanent(reason) or time.monotonic() + delay > deadline:
                raise DatabaseUnavailableError(
                    f"Cannot connect to {settings.db_host}:{settings.db_port} as {role}: {reason}"
                ) from None
            logger.warning("database not ready, retrying", extra={"retry_in_seconds": delay})
            time.sleep(delay)
            delay = min(delay * 2, 5)


def _is_permanent(reason: str) -> bool:
    # libpq gives no SQLSTATE for a failed connection, so the text is the only signal.
    return any(text in reason for text in ("password authentication failed", "does not exist", "permission denied"))


@dataclass(frozen=True)
class DatabaseStatus:
    """What `engine db check` reports."""

    server_version: str
    revision: str | None
    expected_revision: str
    can_create_objects: bool
    can_use_temporary_tables: bool
    round_trip_ms: float

    @property
    def problems(self) -> list[str]:
        """Return every reason why the pipeline must not run."""
        found = []
        if self.revision != self.expected_revision:
            found.append(
                f"schema is at {self.revision or 'no revision'}, expected {self.expected_revision}: "
                "run `engine db migrate`"
            )
        if self.can_create_objects:
            found.append("the application role can create schema objects, which it must not")
        if not self.can_use_temporary_tables:
            found.append("the application role lacks a privilege on the database: run `engine db bootstrap`")
        return found


def check_database(settings: Settings, expected_revision: str, wait_seconds: float = 0) -> DatabaseStatus:
    """Inspect the database as the application role."""
    with connect(settings, Role.APP, wait_seconds=wait_seconds) as conn:
        started = time.perf_counter()
        conn.execute("SELECT 1")
        round_trip_ms = (time.perf_counter() - started) * 1000
        row = conn.execute(
            "SELECT current_setting('server_version'), has_schema_privilege('public', 'CREATE'), "
            "has_database_privilege(current_database(), 'TEMPORARY'), "
            "to_regclass('alembic_version') IS NOT NULL"
        ).fetchone()
        assert row is not None  # noqa: S101 - narrows the type; the query always returns one row
        version, can_create, can_use_temporary, is_migrated = row
        revision = conn.execute("SELECT version_num FROM alembic_version").fetchone() if is_migrated else None
    return DatabaseStatus(
        version, revision[0] if revision else None, expected_revision, can_create, can_use_temporary, round_trip_ms
    )
