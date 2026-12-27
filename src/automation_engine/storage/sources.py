"""Sources and what people concluded about collecting them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date

import psycopg
from psycopg.rows import class_row, dict_row

from automation_engine.core.errors import EngineError


@dataclass(frozen=True)
class Source:
    """A registered source with the state of its permission."""

    job_source_id: int
    source_key: str
    source_type: str
    is_enabled: bool
    decision: str | None
    review_due_on: date | None
    has_approval: bool

    @property
    def obstacle(self) -> str | None:
        """Say why this source may not be collected, or None when it may."""
        if self.decision is None:
            return "not assessed"
        if self.decision == "rejected":
            return "rejected"
        if not self.has_approval:
            return "approval lapsed"
        return None if self.is_enabled else "approved, but disabled"


_SELECT = """
SELECT s.job_source_id, s.source_key, s.source_type, s.is_enabled, a.decision, a.review_due_on,
       current_source_approval(s.job_source_id) IS NOT NULL AS has_approval
FROM job_sources s
LEFT JOIN LATERAL (
    SELECT decision, review_due_on FROM source_permission_assessments
    WHERE job_source_id = s.job_source_id ORDER BY assessment_id DESC LIMIT 1
) a ON true"""


def find_all(conn: psycopg.Connection) -> list[Source]:
    """Return every registered source."""
    return conn.cursor(row_factory=class_row(Source)).execute(f"{_SELECT} ORDER BY s.source_key").fetchall()


def find(conn: psycopg.Connection, source_key: str) -> Source:
    """Return one source."""
    query = f"{_SELECT} WHERE s.source_key = %s"
    source = conn.cursor(row_factory=class_row(Source)).execute(query, (source_key,)).fetchone()
    if source is None:
        raise EngineError(f"Source {source_key} is not registered. Run `engine source add {source_key}`")
    return source


def add(conn: psycopg.Connection, source_key: str, source_type: str, lists_all_open: bool) -> bool:
    """Register a disabled source and tell whether it is new."""
    return (
        conn.execute(
            """INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES (%s, %s, %s)
               ON CONFLICT (source_key) DO NOTHING""",
            (source_key, source_type, lists_all_open),
        ).rowcount
        == 1
    )


def set_enabled(conn: psycopg.Connection, job_source_id: int, enabled: bool) -> None:
    """Switch a source on or off. The database refuses "on" without a current approval."""
    conn.execute("UPDATE job_sources SET is_enabled = %s WHERE job_source_id = %s", (enabled, job_source_id))


ASSESSMENT_FIELDS = (
    "assessed_by", "assessed_on", "terms_url", "terms_version", "automated_access", "data_retention",
    "conditions", "decision", "rationale", "review_due_on",
)  # fmt: skip


def record_assessment(conn: psycopg.Connection, job_source_id: int, assessment: Mapping[str, object]) -> None:
    """Add an assessment. Earlier ones stay as they are."""
    columns = ", ".join(ASSESSMENT_FIELDS)
    values = ", ".join(f"%({name})s" for name in ASSESSMENT_FIELDS)
    conn.execute(
        f"INSERT INTO source_permission_assessments (job_source_id, {columns}) VALUES (%(source)s, {values})",  # noqa: S608
        {**assessment, "source": job_source_id},
    )


def assessments(conn: psycopg.Connection, job_source_id: int) -> list[dict[str, object]]:
    """Return every assessment of a source, newest first."""
    query = f"""SELECT {", ".join(ASSESSMENT_FIELDS)}, recorded_at FROM source_permission_assessments
                WHERE job_source_id = %s ORDER BY assessment_id DESC"""  # noqa: S608 - fixed column names
    return conn.cursor(row_factory=dict_row).execute(query, (job_source_id,)).fetchall()
