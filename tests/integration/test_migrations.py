"""Migrations build the documented schema, are repeatable, and refuse to destroy data by accident."""
from __future__ import annotations

from argparse import Namespace

import pytest
from alembic import command

from automation_engine.core.settings import Settings
from automation_engine.storage.database import Role, connect
from automation_engine.storage.migrations import alembic_config, expected_revision, migrate
from tools import build_schema_docs
from tools.schema_db import temporary_database

CATALOG = """
SELECT 'column', c.relname, a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull::text
    FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'v') AND a.attnum > 0
UNION ALL SELECT 'constraint', conrelid::regclass::text, conname, pg_get_constraintdef(oid), '' FROM pg_constraint WHERE connamespace = 'public'::regnamespace
UNION ALL SELECT 'index', tablename, indexname, indexdef, '' FROM pg_indexes WHERE schemaname = 'public'
UNION ALL SELECT 'trigger', tgrelid::regclass::text, tgname, pg_get_triggerdef(oid), '' FROM pg_trigger WHERE NOT tgisinternal
UNION ALL SELECT 'function', proname, '', prosrc, '' FROM pg_proc WHERE pronamespace = 'public'::regnamespace
UNION ALL SELECT 'grant', table_name, grantee, privilege_type, '' FROM information_schema.table_privileges WHERE table_schema = 'public'
UNION ALL SELECT 'column grant', table_name || '.' || column_name, grantee, privilege_type, '' FROM information_schema.column_privileges WHERE table_schema = 'public'
ORDER BY 1, 2, 3, 4"""


def catalog(settings: Settings, name: str) -> list[tuple]:
    with connect(settings, Role.OWNER, dbname=name) as conn:
        return conn.execute(CATALOG).fetchall()


def test_down_and_up_restores_the_same_schema_and_repeating_changes_nothing(settings):
    with temporary_database() as name:
        before = catalog(settings, name)
        migrate(settings, name)
        assert catalog(settings, name) == before

        config = alembic_config(settings, name)
        config.cmd_opts = Namespace(x=["confirm=drop-all-data"])
        command.downgrade(config, "base")
        left = {row[1] for row in catalog(settings, name)}
        assert left <= {"alembic_version", "alembic_version.version_num"}

        migrate(settings, name)
        assert catalog(settings, name) == before


def test_downgrade_that_would_delete_data_needs_confirmation(settings):
    with temporary_database() as name:
        with pytest.raises(RuntimeError, match="deletes all data"):
            command.downgrade(alembic_config(settings, name), "base")
        with connect(settings, Role.OWNER, dbname=name) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (expected_revision(),)


def test_failed_migration_leaves_nothing_behind(settings):
    with temporary_database(migrated=False) as name:
        with connect(settings, Role.OWNER, dbname=name) as conn:
            conn.execute("CREATE TABLE ai_invocations (conflict int)")  # created late in 0001, so most of it has run by then
        with pytest.raises(Exception, match="already exists"):
            migrate(settings, name)
        with connect(settings, Role.OWNER, dbname=name) as conn:
            assert conn.execute("SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'").fetchall() == [("ai_invocations",)]


def test_generated_schema_documents_are_current(monkeypatch):
    monkeypatch.setattr("sys.argv", ["build_schema_docs", "--check"])
    assert build_schema_docs.main() == 0, "run: python -m tools.build_schema_docs"
