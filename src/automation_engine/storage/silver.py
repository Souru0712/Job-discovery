"""Load normalized adverts into the job tables with set-based statements."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass

import psycopg

from automation_engine.core.errors import EngineError
from automation_engine.processing.listings import NORMALIZER_VERSION, NormalizedRecord, Reject
from automation_engine.storage.batches import Batch

_COLUMNS = (
    "position", "bronze_record_id", "external_id", "source_url", "requisition_id", "title", "normalized_title",
    "company_name", "normalized_company", "locations", "location_parts", "employment_type", "workplace_type",
    "salary_min", "salary_max", "salary_currency", "salary_interval", "salary_basis", "posted_at", "posted_at_basis",
    "description_text", "content_hash",
)  # fmt: skip

_CREATE_INCOMING = """
CREATE TEMPORARY TABLE incoming (
    position integer, bronze_record_id text, external_id text, source_url text, requisition_id text, title text, normalized_title text,
    company_name text, normalized_company text, locations text[], location_parts jsonb, employment_type text, workplace_type text,
    salary_min numeric, salary_max numeric, salary_currency text, salary_interval text, salary_basis text, posted_at timestamptz, posted_at_basis text,
    description_text text, content_hash text,
    source_listing_id bigint, job_id bigint, previous_hash text, change_type text
) ON COMMIT DROP"""  # noqa: E501

# Each statement works on the whole batch, because one round trip per record costs more than the work itself (E-009).
_ADD_COMPANIES = """
INSERT INTO companies (name, normalized_name)
SELECT DISTINCT ON (normalized_company) company_name, normalized_company FROM incoming ORDER BY normalized_company, position
ON CONFLICT (normalized_name) DO NOTHING"""

_MATCH_KNOWN = """
UPDATE incoming i SET source_listing_id = l.source_listing_id, job_id = l.job_id, previous_hash = l.content_hash
FROM (
    SELECT l.source_listing_id, l.external_id, l.job_id, s.content_hash
    FROM source_listings l
    LEFT JOIN LATERAL (
        SELECT content_hash FROM job_listing_snapshots
        WHERE source_listing_id = l.source_listing_id ORDER BY observed_at DESC, snapshot_id DESC LIMIT 1
    ) s ON true
    WHERE l.job_source_id = %(source)s AND l.external_id IN (SELECT external_id FROM incoming)
) l
WHERE l.external_id = i.external_id"""

# Numbered before inserting, so that adverts can refer to their new job.
_CLASSIFY = """
UPDATE incoming SET
    job_id = COALESCE(job_id, nextval('job_listings_job_id_seq')),
    change_type = CASE WHEN job_id IS NULL THEN 'new' WHEN previous_hash IS DISTINCT FROM content_hash THEN 'changed' END"""

# One job per new advert. Recognizing the same job in another source is a later step (ADR-004).
_ADD_JOBS = """
INSERT INTO job_listings (job_id, company_id, title, normalized_title, first_seen_at) OVERRIDING SYSTEM VALUE
SELECT i.job_id, c.company_id, i.title, i.normalized_title, %(observed)s
FROM incoming i JOIN companies c ON c.normalized_name = i.normalized_company
WHERE i.change_type = 'new' ORDER BY i.position"""

_ADD_ADVERTS = """
INSERT INTO source_listings (job_source_id, external_id, job_id, source_url, requisition_id, first_seen_at, last_seen_at)
SELECT %(source)s, external_id, job_id, source_url, requisition_id, %(observed)s, %(observed)s
FROM incoming WHERE change_type = 'new' ORDER BY position"""

_FIND_ADDED = """
UPDATE incoming i SET source_listing_id = l.source_listing_id FROM source_listings l
WHERE i.change_type = 'new' AND l.job_source_id = %(source)s AND l.external_id = i.external_id"""

_REFRESH_ADVERTS = """
UPDATE source_listings l SET last_seen_at = GREATEST(l.last_seen_at, %(observed)s), source_url = i.source_url, requisition_id = i.requisition_id
FROM incoming i WHERE l.source_listing_id = i.source_listing_id AND i.change_type IS DISTINCT FROM 'new'"""

_ADD_SNAPSHOTS = """
INSERT INTO job_listing_snapshots (
    source_listing_id, batch_id, normalizer_version, bronze_record_id, change_type, observed_at, content_hash, title, company_name,
    locations, employment_type, workplace_type, salary_min, salary_max, salary_currency, salary_interval, salary_basis,
    posted_at, posted_at_basis, description_text)
SELECT source_listing_id, %(batch)s, %(version)s, bronze_record_id, change_type, %(observed)s, content_hash, title, company_name,
    locations, employment_type, workplace_type, salary_min, salary_max, salary_currency, salary_interval, salary_basis,
    posted_at, posted_at_basis, description_text
FROM incoming WHERE change_type IS NOT NULL ORDER BY position"""

# With one source per job, the newest snapshot supplies every canonical value. Choosing between sources comes with ADR-004.
_UPDATE_JOBS = """
UPDATE job_listings j SET
    company_id = c.company_id, title = i.title, normalized_title = i.normalized_title,
    employment_type = i.employment_type, workplace_type = i.workplace_type,
    salary_min = i.salary_min, salary_max = i.salary_max, salary_currency = i.salary_currency,
    salary_interval = i.salary_interval, salary_basis = i.salary_basis,
    posted_at = i.posted_at, posted_at_basis = i.posted_at_basis, primary_snapshot_id = s.snapshot_id
FROM incoming i
JOIN companies c ON c.normalized_name = i.normalized_company
JOIN job_listing_snapshots s ON s.source_listing_id = i.source_listing_id AND s.batch_id = %(batch)s AND s.normalizer_version = %(version)s
WHERE j.job_id = i.job_id AND i.change_type IS NOT NULL"""

_CLEAR_LOCATIONS = (
    "DELETE FROM job_locations WHERE job_id IN (SELECT job_id FROM incoming WHERE change_type = 'changed')"
)

_ADD_LOCATIONS = """
INSERT INTO job_locations (job_id, location_key, raw_text, city, region, country_code)
SELECT i.job_id, p.location_key, p.raw_text, p.city, p.region, p.country_code
FROM incoming i
CROSS JOIN LATERAL jsonb_to_recordset(i.location_parts) AS p (location_key text, raw_text text, city text, region text, country_code text)
WHERE i.change_type IS NOT NULL"""

_COUNT = """
SELECT count(*) FILTER (WHERE i.change_type = 'new'), count(*) FILTER (WHERE i.change_type = 'changed'),
       count(*) FILTER (WHERE i.change_type IS NULL), count(l.source_listing_id)
FROM incoming i LEFT JOIN source_listings l ON l.source_listing_id = i.source_listing_id AND l.last_seen_at >= %(observed)s"""


@dataclass(frozen=True)
class LoadCounts:
    """What one load did."""

    new: int
    changed: int
    unchanged: int
    rejected: int

    @property
    def accepted(self) -> int:
        """Return the number of records that became or confirmed an advert."""
        return self.new + self.changed + self.unchanged


def load(
    conn: psycopg.Connection, batch: Batch, records: Sequence[NormalizedRecord], rejects: Sequence[Reject]
) -> LoadCounts:
    """Write one batch. The caller owns the transaction, which also changes the batch state."""
    parameters = {
        "source": batch.job_source_id,
        "batch": batch.batch_id,
        "observed": batch.started_at,
        "version": NORMALIZER_VERSION,
    }
    conn.execute(_CREATE_INCOMING)
    with conn.cursor().copy(f"COPY incoming ({', '.join(_COLUMNS)}) FROM STDIN") as copy:
        for position, record in enumerate(records):
            copy.write_row(_row(position, record))
    conn.execute("ANALYZE incoming")  # temporary tables have no statistics, and the joins below need them
    for statement in (_ADD_COMPANIES, _MATCH_KNOWN, _CLASSIFY, _ADD_JOBS, _ADD_ADVERTS, _FIND_ADDED, _REFRESH_ADVERTS,
                      _ADD_SNAPSHOTS, _UPDATE_JOBS, _CLEAR_LOCATIONS, _ADD_LOCATIONS):  # fmt: skip
        conn.execute(statement, parameters)

    counted = conn.execute(_COUNT, parameters).fetchone()
    assert counted is not None  # noqa: S101 - narrows the type; an aggregate always returns a row
    new, changed, unchanged, present = counted
    if present != len(records):
        raise EngineError(
            f"{len(records)} records were accepted, but {present} adverts are present. Nothing was loaded"
        )

    with conn.cursor().copy(
        "COPY ingestion_rejects (batch_id, bronze_record_id, stage, error_class, error_message) FROM STDIN"
    ) as copy:
        for reject in rejects:
            copy.write_row(
                (batch.batch_id, reject.bronze_record_id, reject.stage, reject.error_class, reject.error_message)
            )
    return LoadCounts(new, changed, unchanged, len(rejects))


def _row(position: int, record: NormalizedRecord) -> tuple[object, ...]:
    listing = record.listing
    return (
        position, record.bronze_record_id, listing.external_id, listing.source_url, listing.requisition_id, listing.title,
        listing.normalized_title, listing.company_name, listing.normalized_company,
        [location.raw_text for location in listing.locations] or None, json.dumps([asdict(p) for p in listing.locations]),
        listing.employment_type, listing.workplace_type, listing.salary_min, listing.salary_max, listing.salary_currency,
        listing.salary_interval, listing.salary_basis, listing.posted_at, listing.posted_at_basis,
        listing.description_text, listing.content_hash(),
    )  # fmt: skip
