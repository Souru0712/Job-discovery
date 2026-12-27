"""Each login can do its job and nothing more."""
from __future__ import annotations

import pytest
from psycopg import errors, sql

from automation_engine.storage.bootstrap import bootstrap
from automation_engine.storage.database import Role, check_database, connect
from automation_engine.storage.migrations import expected_revision

REFERENCE = {"application_statuses", "application_status_transitions", "alembic_version"}
VERSIONED = {"profile_versions", "preference_versions", "scoring_config_versions"}
APPEND_ONLY = {"source_permission_assessments", "job_listing_snapshots", "user_skills", "job_evaluations", "job_evaluation_details",
               "skill_gap_assessments", "application_events", "pipeline_metrics", "data_quality_results", "ai_invocations"}
REPLACEABLE = {"job_locations", "job_skills"}
PRIVATE = [("preference_versions", "config"), ("profile_versions", "total_experience_years"), ("user_skills", "evidence"),
           ("job_evaluation_details", "explanation"), ("resumes", "file_path"), ("resumes", "notes"),
           ("application_events", "notes"), ("application_events", "details"), ("ai_invocations", "notes")]


@pytest.fixture
def owner(settings, database_name):
    with connect(settings, Role.OWNER, dbname=database_name) as conn:
        yield conn


def test_every_table_grants_exactly_the_intended_rights(owner):
    rows = owner.execute("""SELECT relname, has_table_privilege('engine_app', oid, 'SELECT'), has_table_privilege('engine_app', oid, 'INSERT'),
            has_any_column_privilege('engine_app', oid, 'UPDATE'), has_table_privilege('engine_app', oid, 'DELETE'), has_table_privilege('engine_app', oid, 'TRUNCATE'),
            has_any_column_privilege('engine_reader', oid, 'SELECT'),
            has_any_column_privilege('engine_reader', oid, 'INSERT') OR has_any_column_privilege('engine_reader', oid, 'UPDATE') OR has_table_privilege('engine_reader', oid, 'DELETE')
        FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'""").fetchall()
    assert len(rows) == 31  # 30 tables and alembic_version
    for table, can_select, can_insert, can_update, can_delete, can_truncate, reader_selects, reader_writes in rows:
        assert can_select or table == "alembic_version", table
        assert can_insert == (table not in REFERENCE), table
        assert can_update == (table not in REFERENCE | APPEND_ONLY), table
        assert can_delete == (table in REPLACEABLE), table
        assert not can_truncate and not reader_writes, table
        assert reader_selects or table == "alembic_version", table


def test_version_content_is_not_updatable_by_the_application(owner):
    for table in VERSIONED:
        updatable = owner.execute("SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND has_column_privilege('engine_app', attrelid, attnum, 'UPDATE')", (table,)).fetchall()
        assert updatable == [("activated_at",)], table


@pytest.mark.parametrize("table,column", PRIVATE)
def test_reader_cannot_see_private_columns(settings, database_name, table, column):
    with connect(settings, Role.READER, dbname=database_name) as conn, pytest.raises(errors.InsufficientPrivilege):
        conn.execute(sql.SQL("SELECT {} FROM {}").format(sql.Identifier(column), sql.Identifier(table)))


@pytest.mark.parametrize("view", ["v_opportunity_stage", "v_collectable_sources", "v_listing_history"])
@pytest.mark.parametrize("role", [Role.APP, Role.READER])
def test_views_are_readable(settings, database_name, role, view):
    with connect(settings, role, dbname=database_name) as conn:
        conn.execute(sql.SQL("SELECT * FROM {}").format(sql.Identifier(view)))


@pytest.mark.parametrize("role", [Role.APP, Role.READER])
@pytest.mark.parametrize("statement", ["CREATE TABLE public.x (i int)", "ALTER TABLE companies ADD COLUMN x int", "DROP TABLE companies",
                                       "ALTER TABLE application_events DISABLE TRIGGER ALL", "CREATE ROLE x", "CREATE DATABASE x"])
def test_schema_and_server_changes_are_refused(settings, database_name, role, statement):
    with connect(settings, role, dbname=database_name, autocommit=True) as conn, pytest.raises(errors.InsufficientPrivilege):
        conn.execute(statement)


def test_application_role_can_run_the_whole_lifecycle(settings, database_name):
    """Triggers run as the caller, so missing grants would only show up here."""
    with connect(settings, Role.APP, dbname=database_name) as conn, conn.transaction(force_rollback=True):
        conn.execute("""
            INSERT INTO companies (name, normalized_name) VALUES ('Sample Co', 'sample');
            INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES ('greenhouse:sample', 'greenhouse', true);
            INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
                SELECT job_source_id, 'Sample Person', current_date, 'https://example.com', 'permitted', 'permitted', 'approved', 'test', current_date + 1 FROM job_sources;
            UPDATE job_sources SET is_enabled = true;
            INSERT INTO pipeline_runs (flow_name, trigger_type, logical_date, code_version) VALUES ('t', 'manual', '2026-01-01', 'x');
            INSERT INTO ingestion_batches (run_id, job_source_id) SELECT run_id, job_source_id FROM pipeline_runs, job_sources;
            UPDATE ingestion_batches SET status = 'failed', finished_at = now(), error_class = 'x';
            INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
                SELECT job_source_id, 'Sample Person', current_date, 'https://example.com', 'prohibited', 'permitted', 'rejected', 'test', current_date + 1 FROM job_sources;
            INSERT INTO job_listings (company_id, title, normalized_title, first_seen_at) SELECT company_id, 'T', 't', now() FROM companies;
            INSERT INTO applications (job_id) SELECT job_id FROM job_listings;
            INSERT INTO application_events (application_id, event_type, new_status, occurred_at, event_source) SELECT application_id, 'status_change', 'saved', now(), 'user' FROM applications;
            INSERT INTO application_events (application_id, event_type, new_status, occurred_at, event_source) SELECT application_id, 'status_change', 'applied', now(), 'user' FROM applications;
        """)
        assert conn.execute("SELECT stage FROM v_opportunity_stage").fetchone() == ("applied",)
        assert conn.execute("SELECT is_enabled FROM job_sources").fetchone() == (False,)
        with pytest.raises(errors.RestrictViolation):
            conn.execute("UPDATE applications SET current_status = 'offer'")


def test_other_logins_cannot_connect(settings, database_name):
    """PostgreSQL lets every login into every database unless that is revoked."""
    with connect(settings, Role.ADMIN, dbname=database_name) as conn, conn.transaction(force_rollback=True):
        conn.execute("CREATE ROLE engine_temp_outsider LOGIN")
        allowed = conn.execute("SELECT has_database_privilege('engine_temp_outsider', current_database(), 'CONNECT')").fetchone()
    assert allowed == (False,)


def test_only_the_pipeline_may_use_temporary_tables(owner, settings, database_name):
    rights = [owner.execute("SELECT has_database_privilege(%s, current_database(), 'TEMPORARY')", (role,)).fetchone() for role in ("engine_app", "engine_reader")]
    assert rights == [(True,), (False,)]
    owner.execute(sql.SQL("REVOKE TEMPORARY ON DATABASE {} FROM engine_app").format(sql.Identifier(database_name)))
    owner.commit()
    try:  # as after restoring a dump, which does not bring these grants along
        assert check_database(settings.model_copy(update={"db_name": database_name}), expected_revision()).problems == [
            "the application role lacks a privilege on the database: run `engine db bootstrap`"]
    finally:
        bootstrap(settings, database_name)
    assert check_database(settings.model_copy(update={"db_name": database_name}), expected_revision()).problems == []


def test_engine_logins_are_unprivileged(owner):
    rows = owner.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE 'engine\\_%' AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)").fetchall()
    assert rows == []
