"""Create the logins and the database. Safe to repeat; repeating also applies changed passwords."""

from __future__ import annotations

import logging

import psycopg
from psycopg import sql

from automation_engine.core.errors import ConfigurationError
from automation_engine.core.settings import Settings
from automation_engine.storage.database import Role, connect

logger = logging.getLogger(__name__)


def bootstrap(settings: Settings, dbname: str | None = None) -> list[str]:
    """Create what is missing and return its names."""
    name = dbname or settings.db_name
    created = []
    with connect(settings, Role.ADMIN, dbname="postgres", autocommit=True) as conn:
        # Logins belong to the whole server, and PostgreSQL fails when two sessions alter the same one at once.
        conn.execute("SELECT pg_advisory_lock(hashtext('automation_engine.bootstrap'))")
        for role in (Role.OWNER, Role.APP, Role.READER):
            if _ensure_role(conn, settings, role):
                created.append(role.value)
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            conn.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(name), sql.Identifier(Role.OWNER))
            )
            created.append(name)
        grant_access(conn, name)
    logger.info("database bootstrapped", extra={"database": name, "new_objects": created})
    return created


def grant_access(conn: psycopg.Connection, name: str) -> None:
    """Grant what belongs to the database itself. A copied or restored database does not bring these grants along."""
    database = sql.Identifier(name)
    # By default every login on the server may connect to every database.
    conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(database))
    # The pipeline loads through a temporary table.
    conn.execute(sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO {}").format(database, sql.Identifier(Role.APP)))
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(database, sql.Identifier(Role.READER)))


def _ensure_role(conn: psycopg.Connection, settings: Settings, role: Role) -> bool:
    password = getattr(settings, f"db_{role.name.lower()}_password")
    if password is None:
        raise ConfigurationError(f"ENGINE_DB_{role.name}_PASSWORD is not set. See .env.example")
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role.value,)).fetchone()
    # Hash on the client, so the password never reaches the server log.
    hashed = conn.pgconn.encrypt_password(
        password.get_secret_value().encode(), role.value.encode(), b"scram-sha-256"
    ).decode()
    conn.execute(
        sql.SQL("{} ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}").format(
            sql.SQL("ALTER" if exists else "CREATE"), sql.Identifier(role), sql.Literal(hashed)
        )
    )
    return not exists
