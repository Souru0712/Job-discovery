"""Application errors and their safe description for logs."""

from __future__ import annotations

import psycopg


class EngineError(Exception):
    """Expected failure whose message is safe to show and tells the user what to do."""


class ConfigurationError(EngineError):
    """A setting or configuration file is missing or invalid."""


class DatabaseUnavailableError(EngineError):
    """The database could not be reached or refused the login."""


def describe_error(error: BaseException) -> str:
    """Summarize an exception without row values, which PostgreSQL puts in DETAIL and in data-conversion messages."""
    if not isinstance(error, psycopg.Error):
        return str(error)
    diag = error.diag
    if diag.sqlstate is None:
        # Connection failures have no SQLSTATE; their text names host and user, never the password.
        return str(error).strip() if isinstance(error, psycopg.OperationalError) else type(error).__name__
    parts = [f"sqlstate={diag.sqlstate}"]
    # Class 22 messages quote the offending value, for example: invalid input syntax for type integer: "..."
    if diag.message_primary and not diag.sqlstate.startswith("22"):
        parts.append(diag.message_primary)
    parts += [
        f"{name}={value}" for name in ("table_name", "column_name", "constraint_name") if (value := getattr(diag, name))
    ]
    return " ".join(parts)
