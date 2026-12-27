"""Initial schema.

Revision ID: 0001
Revises:
"""

from alembic import context

from automation_engine.storage.migrations import run_sql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    run_sql("0001_initial_schema.sql")


def downgrade() -> None:
    if context.get_x_argument(as_dictionary=True).get("confirm") != "drop-all-data":
        raise RuntimeError("Downgrading 0001 deletes all data. Pass -x confirm=drop-all-data to do it anyway")
    run_sql("0001_initial_schema.down.sql")
