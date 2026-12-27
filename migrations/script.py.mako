"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
"""

from automation_engine.storage.migrations import run_sql

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade() -> None:
    run_sql("${up_revision}_NAME.sql")


def downgrade() -> None:
    run_sql("${up_revision}_NAME.down.sql")
