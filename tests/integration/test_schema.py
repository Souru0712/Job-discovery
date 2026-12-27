"""Rules the schema must enforce by itself, checked on a freshly migrated database."""
from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from psycopg import errors

from automation_engine.core.settings import Settings
from automation_engine.storage.database import Role, connect

HASH = "a" * 64
NOW = "2026-01-01T00:00:00Z"


@pytest.fixture
def db(settings: Settings, database_name: str) -> Iterator[psycopg.Connection]:
    """Connection holding one job with one source listing; everything is rolled back."""
    conn = connect(settings, Role.OWNER, dbname=database_name)
    conn.execute(f"""
        INSERT INTO pipeline_runs (flow_name, trigger_type, logical_date, code_version) VALUES ('t', 'manual', '2026-01-01', 'x');
        INSERT INTO companies (name, normalized_name) VALUES ('Sample Co', 'sample');
        INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES ('greenhouse:sample', 'greenhouse', true);
        INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
            SELECT job_source_id, 'Sample Person', current_date, 'https://example.com/terms', 'permitted', 'permitted', 'approved', 'test', current_date + 90 FROM job_sources;
        UPDATE job_sources SET is_enabled = true;
        INSERT INTO ingestion_batches (run_id, job_source_id) SELECT run_id, job_source_id FROM pipeline_runs, job_sources;
        INSERT INTO job_listings (company_id, title, normalized_title, first_seen_at) SELECT company_id, 'Data Engineer', 'data engineer', '{NOW}' FROM companies;
        INSERT INTO source_listings (job_source_id, external_id, job_id, first_seen_at, last_seen_at)
            SELECT job_source_id, '1', job_id, '{NOW}', '{NOW}' FROM job_sources, job_listings;
        INSERT INTO skills (skill_key, display_name, category) VALUES ('python', 'Python', 'language');
        INSERT INTO profile_versions (content_hash, is_sample) VALUES ('{HASH}', true);
        INSERT INTO user_skills (profile_version_id, skill_id, proficiency) SELECT profile_version_id, skill_id, 2 FROM profile_versions, skills;
        INSERT INTO preference_versions (content_hash, is_sample, config) VALUES ('{HASH}', true, '{{}}');
        INSERT INTO scoring_config_versions (content_hash, config) VALUES ('{HASH}', '{{}}');
    """)
    yield conn
    conn.rollback()
    conn.close()


def one(conn: psycopg.Connection, query: str, *args: object) -> object:
    row = conn.execute(query, args).fetchone()
    return row[0] if row else None


def snapshot(conn: psycopg.Connection, change: str = "new", version: int = 1, title: str | None = "Data Engineer") -> int:
    closed = change == "closed"
    return one(conn, """INSERT INTO job_listing_snapshots (source_listing_id, batch_id, normalizer_version, bronze_record_id,
        change_type, observed_at, content_hash, title)
        SELECT source_listing_id, batch_id, %s, %s, %s, %s, %s, %s FROM source_listings, ingestion_batches RETURNING snapshot_id""",
        version, None if closed else "1:0", change, NOW, None if closed else HASH, None if closed else title)


def save(conn: psycopg.Connection, status: str = "saved") -> int:
    app = one(conn, "INSERT INTO applications (job_id) SELECT job_id FROM job_listings RETURNING application_id")
    move(conn, app, status)
    return app


def move(conn: psycopg.Connection, app: int, status: str, source: str = "user", notes: str | None = None, previous: str | None = None) -> None:
    conn.execute("""INSERT INTO application_events (application_id, event_type, previous_status, new_status, occurred_at, event_source, notes)
        VALUES (%s, 'status_change', %s, %s, now(), %s, %s)""", (app, previous, status, source, notes))


def evaluate(conn: psycopg.Connection, **override: object) -> int:
    values = {"filter_outcome": "passed", "preference_score": 80, "preference_coverage": 1, "qualification_score": 60,
              "qualification_coverage": 1, "preference_weight": 0.5, "qualification_weight": 0.5, "overall_score": 70} | override
    snap = one(conn, "SELECT max(snapshot_id) FROM job_listing_snapshots") or snapshot(conn)
    return one(conn, f"""INSERT INTO job_evaluations (job_id, snapshot_id, profile_version_id, preference_version_id, scoring_config_version_id,
            ruleset_version, run_id, {', '.join(values)})
        SELECT (SELECT job_id FROM job_listings), %s, (SELECT max(profile_version_id) FROM profile_versions),
            (SELECT max(preference_version_id) FROM preference_versions), (SELECT max(scoring_config_version_id) FROM scoring_config_versions),
            1, (SELECT run_id FROM pipeline_runs), {', '.join(['%s'] * len(values))} RETURNING evaluation_id""", snap, *values.values())


def assess(conn: psycopg.Connection, decision: str = "approved", access: str = "permitted", retention: str = "permitted", due_in_days: int = 90, read_days_ago: int = 0) -> None:
    conn.execute("""INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
        SELECT job_source_id, 'Sample Person', current_date - %s::int, 'https://example.com/terms', %s, %s, %s, 'test', current_date + %s::int FROM job_sources""",
        (read_days_ago, access, retention, decision, due_in_days))


def fetch(conn: psycopg.Connection, attempt: int) -> int:
    return one(conn, "INSERT INTO ingestion_batches (run_id, job_source_id, attempt) SELECT run_id, job_source_id, %s FROM pipeline_runs, job_sources RETURNING batch_id", attempt)


def store(conn: psycopg.Connection) -> None:
    conn.execute("UPDATE ingestion_batches SET status = 'stored', finished_at = now(), is_complete = true, records_fetched = 10, bronze_path = 'p', bronze_sha256 = %s, payload_sha256 = %s", (HASH, HASH))


# --- lifecycle -----------------------------------------------------------------------

def test_full_lifecycle_keeps_every_step(db):
    app = save(db)
    for status in ("resume_prepared", "applied", "interview", "offer"):
        move(db, app, status)
    history = db.execute("SELECT previous_status, new_status FROM application_events ORDER BY event_id").fetchall()
    assert history == [(None, "saved"), ("saved", "resume_prepared"), ("resume_prepared", "applied"), ("applied", "interview"), ("interview", "offer")]
    assert one(db, "SELECT current_status FROM applications") == "offer"


@pytest.mark.parametrize("path", [["saved", "offer"], ["saved", "interview"], ["applied", "saved"], ["applied", "rejected", "interview"]])
def test_invalid_transition_is_rejected(db, path):
    app = save(db, path[0])
    for status in path[1:-1]:
        move(db, app, status)
    with pytest.raises(errors.CheckViolation, match="invalid transition"):
        move(db, app, path[-1])


def test_application_cannot_start_midway(db):
    with pytest.raises(errors.CheckViolation, match="cannot start"):
        save(db, "interview")


def test_correction_bypasses_rules_but_needs_notes(db):
    app = save(db, "applied")
    move(db, app, "saved", source="correction", notes="clicked by mistake")
    assert one(db, "SELECT current_status FROM applications") == "saved"
    with pytest.raises(errors.CheckViolation):
        move(db, app, "offer", source="correction")


def test_system_cannot_record_an_application_as_submitted(db):
    app = save(db)
    with pytest.raises(errors.CheckViolation):
        move(db, app, "applied", source="system")


def test_stale_status_is_detected(db):
    app = save(db, "applied")
    with pytest.raises(errors.SerializationFailure):
        move(db, app, "rejected", previous="saved")


def test_status_cannot_be_written_directly(db):
    save(db)
    with pytest.raises(errors.RestrictViolation):
        db.execute("UPDATE applications SET current_status = 'offer'")


def test_application_without_event_fails_at_commit(db):
    db.execute("INSERT INTO applications (job_id) SELECT job_id FROM job_listings")
    with pytest.raises(errors.CheckViolation, match="without an initial status"):
        db.execute("SET CONSTRAINTS ALL IMMEDIATE")


def test_multiple_interviews_do_not_change_status(db):
    app = save(db, "applied")
    move(db, app, "interview")
    for number in (1, 2):
        db.execute("""INSERT INTO application_events (application_id, event_type, occurred_at, event_source, details)
            VALUES (%s, 'interview', now(), 'user', jsonb_build_object('round', %s::int))""", (app, number))
    assert one(db, "SELECT count(*) FROM application_events WHERE event_type = 'interview'") == 2
    assert one(db, "SELECT current_status FROM applications") == "interview"


def test_one_active_application_but_reapplying_is_allowed(db):
    app = save(db, "applied")
    move(db, app, "rejected")
    save(db)
    with pytest.raises(errors.UniqueViolation):
        save(db)


def test_active_application_index_matches_terminal_statuses(db):
    predicate = one(db, "SELECT pg_get_expr(indpred, indrelid) FROM pg_index WHERE indexrelid = 'ux_applications_active_job'::regclass")
    terminal = [r[0] for r in db.execute("SELECT status FROM application_statuses WHERE is_terminal")]
    others = [r[0] for r in db.execute("SELECT status FROM application_statuses WHERE NOT is_terminal")]
    assert all(f"'{s}'" in predicate for s in terminal) and not any(f"'{s}'" in predicate for s in others)


def test_opportunity_stage_is_derived(db):
    stage = "SELECT stage FROM v_opportunity_stage"
    assert one(db, stage) == "discovered"
    evaluate(db)
    assert one(db, stage) == "evaluated"
    save(db)
    assert one(db, stage) == "saved"


# --- history -------------------------------------------------------------------------

@pytest.mark.parametrize("statement", ["UPDATE {} SET {} = {}", "DELETE FROM {}", "TRUNCATE {} CASCADE"])
@pytest.mark.parametrize("table,column", [("job_listing_snapshots", "title"), ("job_evaluations", "overall_score"),
                                          ("job_evaluation_details", "explanation"), ("skill_gap_assessments", "credit"),
                                          ("application_events", "notes"), ("resumes", "file_sha256"),
                                          ("source_permission_assessments", "decision"), ("user_skills", "proficiency"),
                                          ("profile_versions", "total_experience_years"), ("preference_versions", "config"), ("scoring_config_versions", "config")])
def test_history_is_append_only(db, table, column, statement):
    with pytest.raises(errors.RestrictViolation):
        db.execute(statement.format(table, column, column))


def test_replaying_a_batch_is_idempotent_and_new_rules_add_a_row(db):
    snapshot(db)
    snapshot(db, "reprocessed", version=2, title="Senior Data Engineer")
    assert db.execute("SELECT title FROM v_listing_history").fetchall() == [("Senior Data Engineer",)]
    with pytest.raises(errors.UniqueViolation):
        snapshot(db)


def test_closed_snapshot_has_no_raw_record_and_others_must(db):
    snapshot(db, "closed")
    with pytest.raises(errors.CheckViolation):
        db.execute("""INSERT INTO job_listing_snapshots (source_listing_id, batch_id, normalizer_version, change_type, observed_at, content_hash, title)
            SELECT source_listing_id, batch_id, 2, 'changed', now(), %s, 'x' FROM source_listings, ingestion_batches""", (HASH,))


# --- ingestion and evaluation rules ----------------------------------------------------

def test_source_cannot_be_enabled_without_an_assessment(db):
    with pytest.raises(errors.CheckViolation, match="without a current approved permission assessment"):
        db.execute("INSERT INTO job_sources (source_key, source_type, lists_all_open, is_enabled) VALUES ('lever:other', 'lever', true, true)")


def test_an_assessment_covers_only_its_own_source(db):
    db.execute("INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES ('greenhouse:other', 'greenhouse', true)")
    with pytest.raises(errors.CheckViolation):
        db.execute("UPDATE job_sources SET is_enabled = true WHERE source_key = 'greenhouse:other'")


@pytest.mark.parametrize("access,retention", [("prohibited", "permitted"), ("permitted", "prohibited")])
def test_prohibited_use_cannot_be_approved(db, access, retention):
    with pytest.raises(errors.CheckViolation):
        assess(db, access=access, retention=retention)


def test_rejection_disables_the_source_and_blocks_fetching(db):
    assess(db, "rejected")
    assert one(db, "SELECT is_enabled FROM job_sources") is False
    assert one(db, "SELECT count(*) FROM v_collectable_sources") == 0
    with pytest.raises(errors.CheckViolation, match="may not be collected"):
        fetch(db, 2)


def test_lapsed_approval_blocks_fetching_even_while_enabled(db):
    assess(db, due_in_days=0, read_days_ago=30)
    assert one(db, "SELECT is_enabled FROM job_sources") is True
    assert one(db, "SELECT count(*) FROM v_collectable_sources") == 0
    with pytest.raises(errors.CheckViolation, match="may not be collected"):
        fetch(db, 2)


def test_batch_records_the_approval_it_ran_under(db):
    first = one(db, "SELECT assessment_id FROM ingestion_batches")
    assess(db)
    fetch(db, 2)
    assert first is not None and one(db, "SELECT assessment_id FROM ingestion_batches WHERE attempt = 2") > first


def test_retry_adds_an_attempt_and_keeps_the_failed_one(db):
    db.execute("UPDATE ingestion_batches SET status = 'failed', finished_at = now(), error_class = 'ReadTimeout'")
    fetch(db, 2)
    assert db.execute("SELECT attempt, status FROM ingestion_batches ORDER BY attempt").fetchall() == [(1, "failed"), (2, "running")]
    assert one(db, "SELECT count(DISTINCT batch_key) FROM ingestion_batches") == 2
    with pytest.raises(errors.UniqueViolation):
        fetch(db, 2)


def test_stored_batch_waits_for_loading_and_loads_once(db):
    store(db)
    load = "UPDATE ingestion_batches SET status = 'loaded', loaded_at = now(), records_accepted = 9, records_rejected = 1"
    db.execute(load)
    with pytest.raises(errors.CheckViolation, match="loaded -> stored"):
        db.execute("UPDATE ingestion_batches SET status = 'stored', loaded_at = NULL")


def test_batch_cannot_skip_the_bronze_file(db):
    with pytest.raises(errors.CheckViolation, match="running -> loaded"):
        db.execute("UPDATE ingestion_batches SET status = 'loaded', finished_at = now(), loaded_at = now()")


def test_stored_batch_needs_path_and_hash(db):
    with pytest.raises(errors.CheckViolation):
        db.execute("UPDATE ingestion_batches SET status = 'stored', finished_at = now(), records_fetched = 1")


@pytest.mark.parametrize("change", ["bronze_path = 'other'", "bronze_sha256 = repeat('b', 64)", "batch_key = gen_random_uuid()"])
def test_stored_batch_keeps_its_identity_and_file(db, change):
    store(db)
    with pytest.raises(errors.RestrictViolation):
        db.execute(f"UPDATE ingestion_batches SET {change}")


def test_batch_counts_must_reconcile(db):
    store(db)
    with pytest.raises(errors.CheckViolation):
        db.execute("UPDATE ingestion_batches SET status = 'loaded', loaded_at = now(), records_accepted = 8, records_rejected = 1")


def test_failed_batch_cannot_claim_completeness(db):
    with pytest.raises(errors.CheckViolation):
        db.execute("UPDATE ingestion_batches SET status = 'failed', finished_at = now(), error_class = 'Timeout', is_complete = true")


RECREATE = f"""INSERT INTO ingestion_batches (run_id, job_source_id, status, started_at, finished_at, recovered_at, payload_sha256, records_fetched, bronze_path, bronze_sha256)
    SELECT run_id, job_source_id, 'stored', %s::timestamptz, now(), now(), '{HASH}', 1, %s, '{HASH}' FROM pipeline_runs, job_sources"""


def test_recreated_batches_of_one_run_may_share_an_attempt(db):
    for path in ("a", "b"):
        db.execute(RECREATE, ("2026-01-01", path))
    with pytest.raises(errors.UniqueViolation):  # normal batches may still not
        fetch(db, 1)


def test_approval_check_cannot_be_avoided_by_claiming_a_recovery(db):
    db.execute("UPDATE job_sources SET is_enabled = false")
    with pytest.raises(errors.CheckViolation, match="recovered_has_file"):
        db.execute("INSERT INTO ingestion_batches (run_id, job_source_id, recovered_at) SELECT run_id, job_source_id, now() FROM pipeline_runs, job_sources")


def test_recreated_batch_refers_to_the_approval_in_force_when_it_was_collected(db):
    """now() is constant inside this transaction, so the moments are set through recorded_at."""
    db.execute("ALTER TABLE source_permission_assessments DISABLE TRIGGER USER")
    db.execute("UPDATE source_permission_assessments SET recorded_at = '2026-01-01', review_due_on = '2026-03-01', assessed_on = '2025-12-31'")
    first = one(db, "SELECT max(assessment_id) FROM source_permission_assessments")
    assess(db)
    db.execute("UPDATE source_permission_assessments SET recorded_at = '2026-06-01' WHERE assessment_id > %s", (first,))
    second = one(db, "SELECT max(assessment_id) FROM source_permission_assessments")
    # During the first approval, in the gap after it lapsed, before any was recorded, and during the second.
    for day, expected in {"2026-02-01": first, "2026-04-01": second, "2025-06-01": second, "2026-07-01": second}.items():
        db.execute(RECREATE, (day, day))
        assert one(db, "SELECT assessment_id FROM ingestion_batches WHERE bronze_path = %s", day) == expected, day
    assess(db, "rejected")
    db.execute(RECREATE, ("2026-07-01", "still covered"))
    with pytest.raises(errors.CheckViolation, match="no approved assessment covers it"):
        db.execute(RECREATE, ("2026-04-01", "gap, and now rejected"))


@pytest.mark.parametrize("change", ["started_at = started_at - interval '1 day'", "recovered_at = now()"])
def test_collection_time_and_origin_of_a_batch_cannot_change(db, change):
    store(db)
    with pytest.raises(errors.RestrictViolation):
        db.execute(f"UPDATE ingestion_batches SET {change}")


def test_task_rows_must_reconcile(db):
    with pytest.raises(errors.CheckViolation):
        db.execute("INSERT INTO pipeline_tasks (run_id, task_name, rows_in, rows_out, rows_rejected) SELECT run_id, 't', 10, 8, 1 FROM pipeline_runs")


@pytest.mark.parametrize("interval,amount,annual", [("hour", 50, 104000), ("month", 10000, 120000), ("year", 150000, 150000)])
def test_salary_is_annualized(db, interval, amount, annual):
    db.execute("UPDATE job_listings SET salary_max = %s, salary_currency = 'USD', salary_interval = %s, salary_basis = 'structured'", (amount, interval))
    assert one(db, "SELECT salary_max_annual FROM job_listings") == annual


def test_salary_without_currency_is_rejected(db):
    with pytest.raises(errors.CheckViolation):
        db.execute("UPDATE job_listings SET salary_max = 100000")


def test_overall_score_requires_both_scores(db):
    with pytest.raises(errors.CheckViolation):
        evaluate(db, qualification_score=None, qualification_coverage=0)


def test_reevaluating_the_same_inputs_is_rejected_as_duplicate(db):
    evaluate(db)
    with pytest.raises(errors.UniqueViolation):
        evaluate(db)


@pytest.mark.parametrize("new_input", [
    "INSERT INTO profile_versions (content_hash, is_sample) VALUES (repeat('b', 64), true)",
    "INSERT INTO preference_versions (content_hash, is_sample, config) VALUES (repeat('b', 64), true, '{}')",
    "INSERT INTO scoring_config_versions (content_hash, config) VALUES (repeat('b', 64), '{}')",
    "snapshot"])
def test_changing_any_input_adds_an_evaluation_and_keeps_the_old_one(db, new_input):
    first = evaluate(db)
    if new_input == "snapshot":
        snapshot(db, "reprocessed", version=2)
    else:
        db.execute(new_input)
    second = evaluate(db, overall_score=71)
    assert db.execute("SELECT evaluation_id, overall_score FROM job_evaluations ORDER BY evaluation_id").fetchall() == [(first, 70), (second, 71)]


@pytest.mark.parametrize("column", ["snapshot_id", "profile_version_id", "preference_version_id", "scoring_config_version_id"])
def test_evaluation_must_reference_every_input(db, column):
    assert one(db, "SELECT attnotnull FROM pg_attribute WHERE attrelid = 'job_evaluations'::regclass AND attname = %s", column)
    assert one(db, "SELECT count(*) FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey) "
                   "WHERE c.conrelid = 'job_evaluations'::regclass AND c.contype = 'f' AND a.attname = %s", column) == 1


@pytest.mark.parametrize("table", ["profile_versions", "preference_versions", "scoring_config_versions"])
def test_returning_to_an_earlier_version_is_allowed(db, table):
    db.execute(f"UPDATE {table} SET activated_at = now() + interval '1 hour'")


@pytest.mark.parametrize("gap,user,evidence,credit,valid", [
    ("met", 3, True, 1, True), ("missing", None, False, 0, True), ("insufficient_proficiency", 1, True, 0.5, True), ("no_evidence", 2, False, 0.5, True),
    ("missing", None, False, 0.5, False), ("met", 1, True, 1, False), ("no_evidence", 2, True, 0.5, False), ("met", 3, True, 0.9, False)])
def test_gap_type_is_consistent_with_levels(db, gap, user, evidence, credit, valid):
    evaluation = evaluate(db)
    statement = """INSERT INTO skill_gap_assessments SELECT %s, skill_id, 'required', 2, true, %s, %s, %s, %s, 1 FROM skills"""
    if valid:
        db.execute(statement, (evaluation, user, evidence, gap, credit))
    else:
        with pytest.raises(errors.CheckViolation):
            db.execute(statement, (evaluation, user, evidence, gap, credit))


def test_ai_token_counts_need_a_reported_source(db):
    with pytest.raises(errors.CheckViolation):
        db.execute("INSERT INTO ai_invocations (occurred_at, purpose, tool, input_tokens) VALUES (now(), 'review', 'Claude Code', 10)")
