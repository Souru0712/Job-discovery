-- Migration 0002: least-privilege grants. The roles are created by `engine db bootstrap`, because roles belong to the
-- server rather than to one database. A table added later must grant its own privileges; a test fails if it does not.

GRANT USAGE ON SCHEMA public TO engine_app, engine_reader;

-- engine_app runs the pipeline. It cannot change the schema, delete history or edit the lifecycle rules.
GRANT SELECT ON ALL TABLES IN SCHEMA public TO engine_app;

GRANT INSERT ON
    pipeline_runs, pipeline_tasks, companies, job_sources, source_permission_assessments, ingestion_batches, ingestion_rejects,
    role_categories, job_listings, job_locations, source_listings, job_listing_snapshots, job_match_candidates,
    skills, job_skills, profile_versions, preference_versions, user_skills,
    scoring_config_versions, job_evaluations, job_evaluation_details, skill_gap_assessments,
    resumes, applications, application_events, pipeline_metrics, data_quality_results, ai_invocations
    TO engine_app;

GRANT UPDATE ON
    pipeline_runs, pipeline_tasks, companies, job_sources, ingestion_batches, role_categories, job_listings, job_locations,
    source_listings, job_match_candidates, skills, job_skills
    TO engine_app;
GRANT UPDATE (resolved_at) ON ingestion_rejects TO engine_app;
GRANT UPDATE (activated_at) ON profile_versions, preference_versions, scoring_config_versions TO engine_app;
GRANT UPDATE (file_path, notes) ON resumes TO engine_app;
-- current_status is included because the event trigger runs as the caller; guard_application_status() blocks direct writes.
GRANT UPDATE (resume_id, current_status) ON applications TO engine_app;

-- Current-state child rows are replaced as a set. Nothing else can be deleted.
GRANT DELETE ON job_locations, job_skills TO engine_app;

-- engine_reader serves reports and Power BI. Tables with private columns are granted column by column.
GRANT SELECT ON
    pipeline_runs, pipeline_tasks, companies, job_sources, source_permission_assessments, ingestion_batches, ingestion_rejects,
    role_categories, job_listings, job_locations, source_listings, job_listing_snapshots, job_match_candidates,
    skills, job_skills, scoring_config_versions, job_evaluations, skill_gap_assessments,
    application_statuses, application_status_transitions, applications, pipeline_metrics, data_quality_results,
    v_opportunity_stage, v_collectable_sources, v_listing_history
    TO engine_reader;
GRANT SELECT (profile_version_id, content_hash, is_sample, created_at, activated_at) ON profile_versions TO engine_reader;
GRANT SELECT (preference_version_id, content_hash, is_sample, created_at, activated_at) ON preference_versions TO engine_reader;
GRANT SELECT (profile_version_id, skill_id, proficiency, years) ON user_skills TO engine_reader;
-- explanation is withheld because it compares the advert with private targets such as salary.
GRANT SELECT (evaluation_id, component, dimension, outcome, score, weight) ON job_evaluation_details TO engine_reader;
GRANT SELECT (resume_id, label, version_number, created_at) ON resumes TO engine_reader;
GRANT SELECT (event_id, application_id, event_type, previous_status, new_status, occurred_at, recorded_at, event_source, scheduled_for)
    ON application_events TO engine_reader;
GRANT SELECT (invocation_id, occurred_at, purpose, tool, model, input_tokens, output_tokens, usage_source) ON ai_invocations TO engine_reader;
