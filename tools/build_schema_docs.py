"""Generate the data dictionary and logical ERD from the migrations' comments and a freshly migrated catalog."""
from __future__ import annotations

import re
import sys

import psycopg

from automation_engine.core.settings import PROJECT_ROOT, get_settings
from automation_engine.storage.database import Role, connection_string
from tools.schema_db import temporary_database

DICTIONARY_PATH = PROJECT_ROOT / "docs" / "data_dictionary.md"
ERD_PATH = PROJECT_ROOT / "docs" / "diagrams" / "logical_erd.md"
COMMAND = "python -m tools.build_schema_docs"
REQUIRED_TAGS = ("purpose", "grain", "history")

COLUMNS_SQL = """
SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), NOT a.attnotnull,
       CASE WHEN a.attidentity <> '' THEN 'identity' WHEN a.attgenerated <> '' THEN 'generated'
            ELSE pg_get_expr(d.adbin, d.adrelid) END
FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
WHERE c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace AND c.relname <> 'alembic_version' ORDER BY c.oid, a.attnum"""
CONSTRAINTS_SQL = """
SELECT conrelid::regclass::text, contype::text, pg_get_constraintdef(oid) FROM pg_constraint
WHERE connamespace = 'public'::regnamespace AND conrelid <> 'alembic_version'::regclass AND contype IN ('p', 'f', 'u', 'c')
ORDER BY conrelid, array_position(ARRAY['p','f','u','c'], contype::text), conname"""
KEYS_SQL = """
SELECT c.conrelid::regclass::text, a.attname, c.contype::text, c.confrelid::regclass::text, NOT a.attnotnull
FROM pg_constraint c CROSS JOIN LATERAL unnest(c.conkey) k JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k
WHERE c.connamespace = 'public'::regnamespace AND c.conrelid <> 'alembic_version'::regclass AND c.contype IN ('p', 'f', 'u') ORDER BY c.conrelid, a.attnum"""
TRIGGERS_SQL = """
SELECT tgrelid::regclass::text, tgname, tgfoid::regproc::text FROM pg_trigger
WHERE NOT tgisinternal ORDER BY tgrelid, tgname"""


def migration_sql() -> str:
    """Return the upgrade SQL of every migration, in order."""
    folder = PROJECT_ROOT / "migrations" / "sql"
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(folder.glob("*.sql")) if not p.name.endswith(".down.sql"))


def parse_comments(ddl: str) -> tuple[dict[str, dict[str, str]], dict[tuple[str, str], str], dict[str, list[tuple[str, str]]]]:
    """Return table tags, column descriptions and index reasons found in the DDL."""
    tables: dict[str, dict[str, str]] = {}
    columns: dict[tuple[str, str], str] = {}
    indexes: dict[str, list[tuple[str, str]]] = {}
    domain, tagged, creating = "", "", ""
    pending_index = ""
    for line in ddl.splitlines():
        if m := re.match(r"-- @column (\w+)\.(\w+) (.+)", line):  # for columns that later migrations add or rename
            columns[m[1], m[2]] = m[3]
        elif m := re.match(r"-- @(\w+) (.+)", line):
            tag, text = m.groups()
            if tag == "domain":
                domain = text
            elif tag == "table":
                tagged = text
                tables[tagged] = {"domain": domain}
            else:
                tables[tagged][tag] = text
        elif m := re.match(r"CREATE TABLE (\w+)", line):
            creating = m.group(1)
        elif line.startswith(")"):
            creating = ""
        elif creating and (m := re.match(r"    ([a-z_0-9]+)\s.*?-- (.+)$", line)):
            columns[creating, m.group(1)] = m.group(2)
        if re.match(r"CREATE (UNIQUE )?INDEX", line) or pending_index:
            pending_index = f"{pending_index} {line.strip()}".strip()
            if ";" in line:
                statement, _, reason = pending_index.partition(";")
                table = re.search(r" ON (\w+)", statement).group(1)
                definition = re.sub(r"CREATE (UNIQUE )?INDEX (\w+) ON \w+ ", lambda x: f"{x[2]} {x[1] or ''}", statement)
                indexes.setdefault(table, []).append((definition, reason.replace("-- why:", "").strip()))
                pending_index = ""
    return tables, columns, indexes


def render_dictionary(url: str) -> str:
    """Render the dictionary, failing if any table, column or index is undocumented."""
    tables, descriptions, indexes = parse_comments(migration_sql())
    with psycopg.connect(url) as conn:
        columns = conn.execute(COLUMNS_SQL).fetchall()
        constraints = conn.execute(CONSTRAINTS_SQL).fetchall()
        triggers = conn.execute(TRIGGERS_SQL).fetchall()

    live = list(dict.fromkeys(row[0] for row in columns))
    problems = [f"{t}: missing @{tag}" for t in live for tag in REQUIRED_TAGS if tag not in tables.get(t, {})]
    problems += [f"{t}.{c}: no description" for t, c, *_ in columns if (t, c) not in descriptions]
    problems += [f"{t}: index without a reason: {d}" for t, items in indexes.items() for d, why in items if not why]
    if problems:
        raise ValueError("Undocumented schema objects:\n" + "\n".join(problems))

    cell = lambda text: str(text).replace("|", "\\|")
    out = ["# Data dictionary", "",
           f"Generated by `{COMMAND}` from the [migrations](../migrations/sql/). Do not edit by hand.", "",
           f"{len(live)} tables, {len(columns)} columns. Primary keys and unique constraints create their own indexes; only additional indexes are listed under **Indexes**.", ""]
    domain = None
    for table in live:
        meta = tables[table]
        if meta["domain"] != domain:
            domain = meta["domain"]
            out += [f"## {domain}", ""]
        out += [f"### {table}", "", meta["purpose"], "", f"- **Grain:** {meta['grain']}", f"- **History:** {meta['history']}", "",
                "| Column | Type | Null | Default | Description |", "|---|---|---|---|---|"]
        out += [f"| {c} | {cell(typ)} | {'yes' if null else 'no'} | {cell(default) if default else ''} | {cell(descriptions[t, c])} |"
                for t, c, typ, null, default in columns if t == table]
        out += ["", "**Constraints**", ""]
        out += [f"- `{definition}`" for t, _, definition in constraints if t == table]
        if table in indexes:
            out += ["", "**Indexes**", ""] + [f"- `{d}`: {why}" for d, why in indexes[table]]
        if rules := [f"- `{name}` runs `{fn}`" for t, name, fn in triggers if t == table]:
            out += ["", "**Triggers**", ""] + rules
        out.append("")
    return "\n".join(out)


def render_erd(url: str) -> str:
    """Render one Mermaid diagram per domain, showing key columns and every foreign key."""
    tables, _, _ = parse_comments(migration_sql())
    with psycopg.connect(url) as conn:
        columns = conn.execute(COLUMNS_SQL).fetchall()
        keys = conn.execute(KEYS_SQL).fetchall()
    roles: dict[tuple[str, str], set[str]] = {}
    for table, column, kind, _, _ in keys:
        roles.setdefault((table, column), set()).add({"p": "PK", "f": "FK", "u": "UK"}[kind])

    out = ["# Logical ERD", "", f"Generated by `{COMMAND}`. Do not edit by hand.", "",
           "Only key columns are shown; the [data dictionary](../data_dictionary.md) lists all of them. "
           "A table without columns belongs to another domain. `|o` means the reference is optional.", ""]
    for domain in dict.fromkeys(meta["domain"] for meta in tables.values()):
        members = [name for name, meta in tables.items() if meta["domain"] == domain]
        out += [f"## {domain}", "", "```mermaid", "erDiagram"]
        for table, column, kind, parent, optional in keys:
            if kind == "f" and table in members:
                out.append(f"    {parent} {'|o' if optional else '||'}--o{{ {table} : {column}")
        for member in members:
            out.append(f"    {member} {{")
            for table, column, typ, _, _ in columns:
                if table == member and (table, column) in roles:
                    marks = ", ".join(sorted(roles[table, column], key=["PK", "FK", "UK"].index))
                    out.append(f"        {typ.split('(')[0].replace(' ', '_')} {column} {marks}")
            out.append("    }")
        out += ["```", ""]
    return "\n".join(out)


def main() -> int:
    """Write both documents, or with --check verify that the committed files are current."""
    with temporary_database() as name:
        url = connection_string(get_settings(), Role.OWNER, name)
        documents = {DICTIONARY_PATH: render_dictionary(url), ERD_PATH: render_erd(url)}
    if "--check" in sys.argv:
        stale = [str(path) for path, text in documents.items() if not path.exists() or path.read_text(encoding="utf-8") != text]
        if stale:
            print("Out of date: " + ", ".join(stale), file=sys.stderr)
        return 1 if stale else 0
    for path, text in documents.items():
        path.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
