"""Least-privilege grants for engine_app and engine_reader.

Revision ID: 0002
Revises: 0001
"""

from automation_engine.storage.migrations import run_sql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("0002_role_privileges.sql")


def downgrade() -> None:
    run_sql("0002_role_privileges.down.sql")
