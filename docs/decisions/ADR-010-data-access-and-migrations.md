# ADR-010: Plain SQL through psycopg, migrations with Alembic

Status: accepted · proposed and approved 2026-12-26 · Requirements: N1, N7

## Problem
Access PostgreSQL from Python and evolve the schema reproducibly. The approved stack does not name tools for this.

## Requirements
Visible SQL, bulk loading, versioned migrations, and few new dependencies.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| SQLAlchemy ORM and Alembic | Less repetitive code; generated migrations | Hides the SQL this project is meant to teach; triggers and partial indexes are still manual |
| **psycopg 3 and Alembic with SQL migrations** | Exact control, fast `COPY`, plans match the code | More SQL to write by hand |
| Numbered SQL files with a custom runner | No dependency | Rebuilds what Alembic already does |

## Decision
Repositories in `storage/` contain the SQL and return Pydantic models. Alembic runs migrations written as SQL. After approval, `docs/design/schema.sql` becomes migration 0001.

## Rationale
Prefect already installs Alembic and SQLAlchemy, so neither is a new dependency. `psycopg` is the only addition, and any PostgreSQL client would be one.

## Other libraries to approve

| Library | Use | Without it |
|---|---|---|
| httpx | HTTP requests | Already installed by Prefect |
| rapidfuzz | Title similarity | Slower standard-library `difflib` |
| pyarrow | Writing Parquet | No practical alternative |
| openpyxl | Excel export | CSV only |
| typer | Command line | More code with `argparse` |
| pytest, hypothesis, ruff, mypy | Development only | n/a |

The full set was resolved together for Python 3.12 on 2026-12-26: 151 packages, no conflicts. Python 3.12 is chosen over the 3.14 also installed here because it is the version that was checked.

## Trade-offs
Hand-written SQL needs integration tests, since a type checker cannot see inside it.

## Validation
Migrations run from empty on every integration test. A test confirms that the migrated schema matches the approved design.

## Reconsider when
Many simple create, read, update and delete screens are needed, for example a web interface.

## In an interview
"I kept SQL visible because I wanted to read the query plans of exactly what runs."

## Amended at the design review, 2026-12-26
The schema moved from `docs/design/schema.sql` to [migration 0001](../../migrations/sql/0001_initial_schema.sql), so there is only one copy. The libraries are now exercised by `tests/integration/test_dependencies.py`, not only resolved. Added: SQLAlchemy and pydantic-settings as direct dependencies, because Alembic's environment and the settings import them; pip-tools and types-PyYAML for development.
