"""Alembic environment. The connection comes from the application settings, so no URL or password is stored here."""

import psycopg
from alembic import context
from sqlalchemy import create_engine, pool

from automation_engine.core.settings import get_settings
from automation_engine.storage.database import Role, connection_string

if context.is_offline_mode():
    raise RuntimeError("Offline mode is not supported: migrations run SQL files on a live connection")

conninfo = context.config.attributes.get("conninfo") or connection_string(get_settings(), Role.OWNER)
engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(conninfo), poolclass=pool.NullPool)

with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()
