"""Recreate batches from Bronze files, and privileges for the bulk load.

Revision ID: 0003
Revises: 0002
"""

from automation_engine.storage.migrations import run_sql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("0003_batch_recovery.sql")


def downgrade() -> None:
    run_sql("0003_batch_recovery.down.sql")
