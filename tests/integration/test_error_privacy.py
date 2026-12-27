"""PostgreSQL quotes the failing row in its errors; the log must not."""
from __future__ import annotations

import pytest
from psycopg import errors

from automation_engine.core.errors import describe_error
from automation_engine.storage.database import Role, connect

PRIVATE = "a very private remark"


@pytest.mark.parametrize("statement,expected", [
    ("INSERT INTO ai_invocations (occurred_at, purpose, tool, input_tokens, notes) VALUES (now(), 'p', 't', 1, %s)", "constraint_name=ai_invocations_check"),
    ("SELECT %s::text::int", "sqlstate=22P02"),
    ("INSERT INTO companies (name, normalized_name) SELECT v, v FROM (VALUES (%s::text)) t (v), generate_series(1, 2)", "constraint_name=companies_normalized_name_key"),
])
def test_row_values_are_left_out(settings, database_name, statement, expected):
    with connect(settings, Role.APP, dbname=database_name) as conn, pytest.raises(errors.DatabaseError) as caught:
        conn.execute(statement, (PRIVATE,))
    assert PRIVATE in str(caught.value), "the raw error contains the value, which is why it is filtered"
    assert PRIVATE not in describe_error(caught.value) and expected in describe_error(caught.value)
