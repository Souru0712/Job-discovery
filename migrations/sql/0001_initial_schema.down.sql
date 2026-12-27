-- Removes every object of migration 0001, including all data. 0001_initial_schema.py refuses to run it without confirmation.
DROP VIEW v_listing_history, v_collectable_sources, v_opportunity_stage;
DROP TABLE
    ai_invocations, data_quality_results, pipeline_metrics,
    application_events, applications, resumes, application_status_transitions, application_statuses,
    skill_gap_assessments, job_evaluation_details, job_evaluations, scoring_config_versions,
    user_skills, preference_versions, profile_versions, job_skills, skills,
    job_match_candidates, job_listing_snapshots, source_listings, job_locations, job_listings, role_categories,
    ingestion_rejects, ingestion_batches, source_permission_assessments, job_sources, companies,
    pipeline_tasks, pipeline_runs
    CASCADE;
DROP FUNCTION
    require_initial_event(), guard_application_status(), apply_application_event(),
    guard_ingestion_batch(), prepare_ingestion_batch(), disable_rejected_source(), require_source_approval(),
    current_source_approval(bigint), reject_history_change();
