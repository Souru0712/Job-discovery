"""Create a throwaway database on the configured server, built the same way as the real one."""
from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from psycopg import sql

from automation_engine.core.settings import get_settings
from automation_engine.storage.bootstrap import bootstrap
from automation_engine.storage.database import Role, connect
from automation_engine.storage.migrations import migrate


@contextmanager
def temporary_database(migrated: bool = True) -> Iterator[str]:
    """Yield the name of a fresh database, dropped on exit."""
    settings = get_settings()
    name = f"engine_temp_{uuid.uuid4().hex[:12]}"
    try:
        bootstrap(settings, name)
        if migrated:
            migrate(settings, name)
        yield name
    finally:
        with connect(settings, Role.ADMIN, dbname="postgres", autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
