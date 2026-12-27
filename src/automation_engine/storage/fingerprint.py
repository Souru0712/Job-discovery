"""What is in a database, in a form that can be compared with a restored copy: rows, rules and numbering."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

import psycopg
from psycopg import sql

# Everything the migrations create, without anything that depends on the server or on who asks.
CATALOG = """
WITH spaces AS (
    SELECT oid, nspname, nspowner, nspacl FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'
), relations AS (
    SELECT c.*, c.oid::regclass::text AS name FROM pg_class c JOIN spaces s ON s.oid = c.relnamespace
)
SELECT 'relation', name, relkind::text, pg_get_userbyid(relowner)::text, '' FROM relations WHERE relkind <> 'i'
UNION ALL SELECT 'column', r.name, a.attname, format_type(a.atttypid, a.atttypmod),
        concat_ws(' ', a.attnotnull, a.attidentity, pg_get_expr(d.adbin, d.adrelid))
    FROM pg_attribute a JOIN relations r ON r.oid = a.attrelid
        LEFT JOIN pg_attrdef d ON (d.adrelid, d.adnum) = (a.attrelid, a.attnum)
    WHERE r.relkind IN ('r', 'p', 'v', 'm') AND a.attnum > 0 AND NOT a.attisdropped
UNION ALL SELECT 'view', name, '', pg_get_viewdef(oid), '' FROM relations WHERE relkind IN ('v', 'm')
UNION ALL SELECT 'index', name, '', pg_get_indexdef(oid), '' FROM relations WHERE relkind = 'i'
UNION ALL SELECT 'constraint', c.conrelid::regclass::text, c.conname, pg_get_constraintdef(c.oid), c.convalidated::text
    FROM pg_constraint c JOIN spaces s ON s.oid = c.connamespace
UNION ALL SELECT 'trigger', tgrelid::regclass::text, tgname, pg_get_triggerdef(oid), tgenabled::text
    FROM pg_trigger WHERE NOT tgisinternal
UNION ALL SELECT 'function', p.oid::regprocedure::text, '', pg_get_functiondef(p.oid), pg_get_userbyid(p.proowner)::text
    FROM pg_proc p JOIN spaces s ON s.oid = p.pronamespace
UNION ALL SELECT 'comment', pg_describe_object(classoid, objoid, objsubid), '', description, ''
    FROM pg_description WHERE objoid IN (SELECT oid FROM relations)
UNION ALL SELECT 'schema grant', nspname, a.grantee::regrole::text, a.privilege_type, a.is_grantable::text
    FROM spaces, aclexplode(coalesce(nspacl, acldefault('n', nspowner))) a
UNION ALL SELECT 'grant', name, a.grantee::regrole::text, a.privilege_type, a.is_grantable::text
    FROM relations, acldefault(CASE relkind WHEN 'S' THEN 's' ELSE 'r' END::"char", relowner) standard,
        aclexplode(coalesce(relacl, standard)) a
    WHERE relkind <> 'i'
UNION ALL SELECT 'column grant', r.name || '.' || c.attname, a.grantee::regrole::text, a.privilege_type,
        a.is_grantable::text
    FROM pg_attribute c JOIN relations r ON r.oid = c.attrelid, aclexplode(c.attacl) a
UNION ALL SELECT 'function grant', p.oid::regprocedure::text, a.grantee::regrole::text, a.privilege_type,
        a.is_grantable::text
    FROM pg_proc p JOIN spaces s ON s.oid = p.pronamespace,
        aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
ORDER BY 1, 2, 3, 4, 5"""

_TABLES = """
SELECT c.oid::regclass::text, n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' ORDER BY 1"""

_SEQUENCES = """
SELECT s.oid::regclass::text, sn.nspname, s.relname, tn.nspname, t.relname, a.attname
FROM pg_depend d
    JOIN pg_class s ON s.oid = d.objid AND s.relkind = 'S' JOIN pg_namespace sn ON sn.oid = s.relnamespace
    JOIN pg_class t ON t.oid = d.refobjid JOIN pg_namespace tn ON tn.oid = t.relnamespace
    JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid
WHERE d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') ORDER BY 1"""

# The text of a row depends on these. The session must not decide what a backup is compared with.
_FIXED_FORMAT = (
    "SET LOCAL TimeZone = 'UTC'; SET LOCAL DateStyle = 'ISO, YMD'; SET LOCAL IntervalStyle = 'postgres'; "
    "SET LOCAL extra_float_digits = 1; SET LOCAL bytea_output = 'hex'; SET LOCAL search_path = public"
)


@dataclass(frozen=True)
class Fingerprint:
    """The state of a database. Two copies with the same content have equal fingerprints."""

    revision: str | None
    schema_sha256: str
    tables: dict[str, dict[str, Any]]


def take(conn: psycopg.Connection) -> Fingerprint:
    """Describe the database as the current transaction sees it."""
    with conn.transaction():
        conn.execute(_FIXED_FORMAT)
        catalog = repr(conn.execute(CATALOG).fetchall())
        tables = {name: _content(conn, schema, table) for name, schema, table in conn.execute(_TABLES).fetchall()}
        revision = None
        if "alembic_version" in tables and (row := conn.execute("SELECT version_num FROM alembic_version").fetchone()):
            revision = row[0]
    return Fingerprint(revision, hashlib.sha256(catalog.encode()).hexdigest(), tables)


def contents(conn: psycopg.Connection) -> dict[str, dict[str, Any]]:
    """Return only the rows and content hash of every table."""
    with conn.transaction():
        conn.execute(_FIXED_FORMAT)
        return {name: _content(conn, schema, table) for name, schema, table in conn.execute(_TABLES).fetchall()}


def _content(conn: psycopg.Connection, schema: str, table: str) -> dict[str, Any]:
    # A sum does not depend on the order of the rows. MD5 finds accidents, and its result is the same in every version.
    row = conn.execute(
        sql.SQL(
            "SELECT count(*), coalesce(sum(('x' || left(md5(t::text), 16))::bit(64)::bigint::numeric), 0)::text "
            "FROM ONLY {} AS t"
        ).format(sql.Identifier(schema, table))
    ).fetchone()
    assert row is not None  # noqa: S101 - narrows the type; an aggregate always returns one row
    return {"rows": row[0], "content": row[1]}


def numbering_problems(conn: psycopg.Connection) -> list[str]:
    """Return every number generator that would repeat a number its table already uses."""
    problems = []
    for name, schema, sequence, table_schema, table, column in conn.execute(_SEQUENCES).fetchall():
        row = conn.execute(
            sql.SQL("SELECT s.last_value, s.is_called, (SELECT max({}) FROM {}) FROM {} AS s").format(
                sql.Identifier(column), sql.Identifier(table_schema, table), sql.Identifier(schema, sequence)
            )
        ).fetchone()
        assert row is not None  # noqa: S101 - narrows the type; a sequence always has one row
        last_value, is_called, highest = row
        if highest is not None and (highest > last_value or (highest == last_value and not is_called)):
            problems.append(f"{name} would repeat a number that {table} already uses")
    return problems


def differences(expected: dict[str, dict[str, Any]], found: dict[str, dict[str, Any]]) -> list[str]:
    """Name every table whose rows differ, without showing any content."""
    problems = [f"table {name} is missing" for name in sorted(expected.keys() - found.keys())]
    problems += [f"table {name} is not in the backup" for name in sorted(found.keys() - expected.keys())]
    for name in sorted(expected.keys() & found.keys()):
        if expected[name]["rows"] != found[name]["rows"]:
            problems.append(f"table {name} has {found[name]['rows']} rows instead of {expected[name]['rows']}")
        elif expected[name] != found[name]:
            problems.append(f"table {name} has the right number of rows, but different content")
    return problems
