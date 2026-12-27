"""Measure each proposed index with and without it, on synthetic data. Run: python -m tests.performance.index_spike"""
from __future__ import annotations

import json
import statistics
import sys
import time

import psycopg

from automation_engine.core.settings import get_settings
from automation_engine.storage.database import Role, connect
from tools.schema_db import temporary_database

JOBS = int(sys.argv[1]) if len(sys.argv) > 1 else 100_000
BOARDS = 200
REPEATS = 7

LOAD = f"""
INSERT INTO pipeline_runs (flow_name, trigger_type, logical_date, code_version) VALUES ('spike', 'benchmark', '2026-01-01', 'spike');
INSERT INTO companies (name, normalized_name) SELECT 'Synthetic ' || i, 'synthetic ' || i FROM generate_series(1, {BOARDS}) i;
INSERT INTO job_sources (source_key, source_type, company_id, lists_all_open)
    SELECT 'greenhouse:s' || i, 'greenhouse', i, true FROM generate_series(1, {BOARDS}) i;
INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
    SELECT i, 'synthetic', current_date, 'https://example.com', 'permitted', 'permitted', 'approved', 'synthetic data', current_date + 1 FROM generate_series(1, {BOARDS}) i;
UPDATE job_sources SET is_enabled = true;
INSERT INTO ingestion_batches (run_id, job_source_id) SELECT 1, i FROM generate_series(1, {BOARDS}) i;
INSERT INTO pipeline_runs (flow_name, trigger_type, logical_date, code_version) SELECT 'spike', 'benchmark', '2026-01-02', 'spike' FROM generate_series(1, 2);
INSERT INTO ingestion_batches (run_id, job_source_id) SELECT r, i FROM generate_series(2, 3) r, generate_series(1, {BOARDS}) i;
INSERT INTO job_listings (company_id, title, normalized_title, first_seen_at, closed_at)
    SELECT 1 + i % {BOARDS}, 'Role ' || i % 997, 'role ' || i % 997, '2026-01-01', CASE WHEN i % 3 = 0 THEN timestamptz '2026-01-03' END
    FROM generate_series(1, {JOBS}) i;
INSERT INTO source_listings (job_source_id, external_id, job_id, first_seen_at, last_seen_at, closed_at)
    SELECT company_id, job_id::text, job_id, first_seen_at, '2026-01-03', closed_at FROM job_listings;
INSERT INTO job_listing_snapshots (source_listing_id, batch_id, normalizer_version, bronze_record_id, change_type, observed_at, content_hash, title, description_text)
    SELECT s.source_listing_id, s.job_source_id + {BOARDS} * v, 1, 'b:' || s.source_listing_id, CASE v WHEN 0 THEN 'new' ELSE 'changed' END,
           timestamptz '2026-01-01' + v * interval '1 day', md5(s.source_listing_id::text || v) || md5(v::text), 'Role', repeat(md5(s.source_listing_id::text), 4)
    FROM generate_series(0, 2) v, source_listings s;
INSERT INTO profile_versions (content_hash, is_sample) VALUES (repeat('a', 64), true);
INSERT INTO preference_versions (content_hash, is_sample, config) SELECT md5(i::text) || md5(i::text), true, '{{}}' FROM generate_series(1, 3) i;
INSERT INTO scoring_config_versions (content_hash, config) VALUES (repeat('a', 64), '{{}}');
INSERT INTO job_evaluations (job_id, snapshot_id, profile_version_id, preference_version_id, scoring_config_version_id, ruleset_version, run_id, filter_outcome, preference_score, preference_coverage,
                             qualification_score, qualification_coverage, preference_weight, qualification_weight, overall_score)
    SELECT source_listing_id, snapshot_id, 1, p, 1, 1, 1, 'passed', x, 1, x, 1, 0.5, 0.5, x
    FROM generate_series(1, 3) p, (SELECT source_listing_id, snapshot_id, (hashtext(snapshot_id::text) & 9999) / 100.0 AS x
                                   FROM job_listing_snapshots WHERE observed_at = '2026-01-03') s;
"""
QUERIES = {
    "ix_evaluations_ranking": ("top 50 ranked open jobs", """
        SELECT j.job_id, j.title, e.overall_score FROM job_evaluations e JOIN job_listings j USING (job_id)
        WHERE e.profile_version_id = 1 AND e.preference_version_id = 3 AND e.scoring_config_version_id = 1 AND e.ruleset_version = 1 AND e.filter_outcome <> 'excluded' AND j.closed_at IS NULL
        ORDER BY e.overall_score DESC NULLS LAST LIMIT 50"""),
    "ix_job_listings_company_title": ("dedup candidates for one company and title", """
        SELECT job_id FROM job_listings WHERE company_id = 7 AND normalized_title = 'role 6'"""),
    "ix_source_listings_job": ("all adverts of 50 jobs", """
        SELECT job_id, source_listing_id FROM source_listings WHERE job_id BETWEEN 5000 AND 5049"""),
}
SNAPSHOT_INDEX = "CREATE INDEX ix_candidate_snapshots ON job_listing_snapshots (source_listing_id, observed_at DESC)"
NOT_ADOPTED = {
    "ix_candidate_open": ("open listings of one board", "CREATE INDEX ix_candidate_open ON source_listings (job_source_id) WHERE closed_at IS NULL", """
        SELECT source_listing_id, external_id FROM source_listings WHERE job_source_id = 7 AND closed_at IS NULL"""),
    "ix_candidate_snapshots": ("latest snapshot for every listing of one board", SNAPSHOT_INDEX, """
        SELECT s.source_listing_id, x.content_hash FROM source_listings s CROSS JOIN LATERAL (
            SELECT content_hash FROM job_listing_snapshots h WHERE h.source_listing_id = s.source_listing_id
            ORDER BY observed_at DESC LIMIT 1) x WHERE s.job_source_id = 7"""),
}
INSERT_COST = """INSERT INTO job_listing_snapshots (source_listing_id, batch_id, normalizer_version, bronze_record_id, change_type, observed_at, content_hash, title)
    SELECT source_listing_id, batch_id, 2, 'b', 'reprocessed', observed_at, content_hash, title FROM job_listing_snapshots WHERE normalizer_version = 1 LIMIT 20000"""


def median_ms(conn: psycopg.Connection, query: str) -> tuple[float, int]:
    """Median execution time after one warm-up, plus shared buffers touched."""
    plans = [conn.execute(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {query}").fetchone()[0][0] for _ in range(REPEATS + 1)][1:]
    return statistics.median(p["Execution Time"] for p in plans), plans[-1]["Plan"]["Shared Hit Blocks"] + plans[-1]["Plan"]["Shared Read Blocks"]


def main() -> None:
    with temporary_database() as name, connect(get_settings(), Role.OWNER, dbname=name, autocommit=True) as conn:
        started = time.perf_counter()
        conn.execute("SET synchronous_commit = off")
        conn.execute(LOAD)
        conn.execute("VACUUM ANALYZE")
        print(f"server={conn.info.server_version} jobs={JOBS} load_s={time.perf_counter() - started:.1f}")
        rows = []
        for index, (label, query) in QUERIES.items():
            size = conn.execute("SELECT pg_relation_size(%s::regclass)", (index,)).fetchone()[0]
            with_ms, with_buffers = median_ms(conn, query)
            with conn.transaction(force_rollback=True):
                conn.execute(f"DROP INDEX {index}")
                without_ms, without_buffers = median_ms(conn, query)
            rows.append(dict(index=index, query=label, with_ms=with_ms, without_ms=without_ms, with_buffers=with_buffers,
                             without_buffers=without_buffers, index_mb=round(size / 2**20, 1)))
        for index, (label, ddl, query) in NOT_ADOPTED.items():
            without_ms, without_buffers = median_ms(conn, query)
            with conn.transaction(force_rollback=True):
                conn.execute(ddl)
                with_ms, with_buffers = median_ms(conn, query)
                size = conn.execute("SELECT pg_relation_size(%s::regclass)", (index,)).fetchone()[0]
            rows.append(dict(index=f"{index} (not adopted)", query=label, with_ms=with_ms, without_ms=without_ms, with_buffers=with_buffers,
                             without_buffers=without_buffers, index_mb=round(size / 2**20, 1)))
        for row in rows:
            print(json.dumps(row))
        for case in ("without", "with"):
            times = []
            for _ in range(4):
                with conn.transaction(force_rollback=True):
                    if case == "with":
                        conn.execute(SNAPSHOT_INDEX)
                    t = time.perf_counter()
                    conn.execute(INSERT_COST)
                    times.append(time.perf_counter() - t)
            print(json.dumps({"insert_20k_snapshots": case + " ix_candidate_snapshots", "median_s": round(statistics.median(times[1:]), 3)}))


if __name__ == "__main__":
    main()
