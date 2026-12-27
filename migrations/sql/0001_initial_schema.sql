-- Migration 0001: initial schema, approved in the design review of 2026-12-26. Never edit after release; add a migration.
-- docs/data_dictionary.md and docs/diagrams/logical_erd.md are generated from the comments in migrations/sql plus the live
-- catalog (tools/build_schema_docs.py). Every column needs a trailing comment; the generator fails without one.

-- =====================================================================================
-- @domain Pipeline operations
-- =====================================================================================

-- @table pipeline_runs
-- @purpose One execution of a flow. Independent of Prefect so history survives an orchestrator change or reset.
-- @grain One row per flow execution.
-- @history Row is updated once, from running to a terminal status. Never deleted.
CREATE TABLE pipeline_runs (
    run_id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    flow_name           text NOT NULL, -- Flow identifier, e.g. job_search_daily
    trigger_type        text NOT NULL CHECK (trigger_type IN ('schedule', 'manual', 'backfill', 'benchmark')), -- What started the run; benchmark runs are excluded from reliability metrics
    logical_date        date NOT NULL, -- Date the run represents; differs from started_at for late runs and backfills
    status              text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'succeeded', 'partial', 'failed')), -- partial = at least one source failed while others completed
    started_at          timestamptz NOT NULL DEFAULT now(), -- Start time (UTC)
    finished_at         timestamptz, -- End time; null while running
    code_version        text NOT NULL, -- Git commit SHA, so measurements can be tied to a version
    orchestrator_run_id text, -- Prefect flow run id; null when run directly
    error_message       text, -- Failure summary; must not contain payloads or secrets
    CHECK ((status = 'running') = (finished_at IS NULL)),
    CHECK (finished_at >= started_at)
);
CREATE INDEX ix_pipeline_runs_flow_started ON pipeline_runs (flow_name, started_at DESC); -- why: last-run status and reliability trends per flow

-- @table pipeline_tasks
-- @purpose Per-stage timing and row counts. Makes silent row loss visible.
-- @grain One row per task, partition (task_key) and attempt.
-- @history Retries add rows; earlier attempts are kept, which is what retry rate is computed from.
CREATE TABLE pipeline_tasks (
    task_id       bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    run_id        bigint NOT NULL REFERENCES pipeline_runs, -- Owning run
    task_name     text NOT NULL, -- Stage name, e.g. fetch, normalize, evaluate
    task_key      text NOT NULL DEFAULT '', -- Partition within the stage, e.g. greenhouse:acme; empty when not partitioned
    attempt       smallint NOT NULL DEFAULT 1 CHECK (attempt >= 1), -- 1 for the first try
    status        text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'succeeded', 'failed', 'skipped')), -- Task outcome
    started_at    timestamptz NOT NULL DEFAULT now(), -- Start time (UTC)
    finished_at   timestamptz, -- End time; null while running
    rows_in       bigint CHECK (rows_in >= 0), -- Records received; null when not record-oriented
    rows_out      bigint CHECK (rows_out >= 0), -- Records passed on
    rows_rejected bigint CHECK (rows_rejected >= 0), -- Records quarantined
    error_class   text, -- Exception class on failure
    error_message text, -- Failure summary; no payloads or secrets
    UNIQUE (run_id, task_name, task_key, attempt),
    CHECK ((status = 'running') = (finished_at IS NULL)),
    CHECK (rows_in IS NULL OR rows_out IS NULL OR rows_in = rows_out + COALESCE(rows_rejected, 0))
);

-- =====================================================================================
-- @domain Ingestion
-- =====================================================================================

-- @table companies
-- @purpose Employer identity shared by job boards and canonical jobs.
-- @grain One row per employer.
-- @history Current state only (SCD type 1); the name each source reported is kept in snapshots.
CREATE TABLE companies (
    company_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    name            text NOT NULL, -- Display name
    normalized_name text NOT NULL UNIQUE, -- Lowercased, legal suffix and punctuation removed; natural key for matching
    website_domain  text, -- Company domain when known
    created_at      timestamptz NOT NULL DEFAULT now() -- Row creation time
);

-- @table job_sources
-- @purpose Registry of collection endpoints. Registering one gives no permission to collect it.
-- @grain One row per endpoint, e.g. one company board on Greenhouse.
-- @history Current state. Disabled rather than deleted, because listings reference it.
CREATE TABLE job_sources (
    job_source_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    source_key        text NOT NULL UNIQUE CHECK (source_key ~ '^[a-z0-9_]+:[A-Za-z0-9_.-]+$'), -- Natural key, type:board, e.g. greenhouse:acme
    source_type       text NOT NULL, -- Adapter name. Validated against the adapter registry, not a CHECK, so new adapters need no migration
    company_id        bigint REFERENCES companies, -- Employer for single-company boards; null for multi-employer feeds
    lists_all_open    boolean NOT NULL, -- True when one fetch returns every open job; only then may absence mean closed
    precedence        smallint NOT NULL DEFAULT 100, -- Lower wins when sources disagree on an attribute
    is_enabled        boolean NOT NULL DEFAULT false -- Whether scheduled runs collect it. A trigger refuses true without a current approved assessment
);

-- @table source_permission_assessments
-- @purpose What a person concluded about collecting one source, after reading its terms.
-- @grain One row per source and assessment. The latest row decides.
-- @history Append-only; UPDATE, DELETE and TRUNCATE are rejected by trigger. A changed conclusion is a new row.
CREATE TABLE source_permission_assessments (
    assessment_id    bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    job_source_id    bigint NOT NULL REFERENCES job_sources, -- Source assessed
    assessed_by      text NOT NULL CHECK (assessed_by <> ''), -- Person who read the terms and takes the decision
    assessed_on      date NOT NULL, -- Date the terms were read
    terms_url        text NOT NULL, -- Terms or documentation that was read
    terms_version    text, -- Version or date printed on the terms; null when they show none
    automated_access text NOT NULL CHECK (automated_access IN ('permitted', 'not_addressed', 'prohibited')), -- What the terms say about automated collection
    data_retention   text NOT NULL CHECK (data_retention IN ('permitted', 'not_addressed', 'prohibited')), -- What the terms say about keeping the data; Bronze keeps it permanently
    conditions       text, -- Limits to respect, such as request rate or attribution; null when none
    decision         text NOT NULL CHECK (decision IN ('approved', 'rejected')), -- Conclusion
    rationale        text NOT NULL CHECK (rationale <> ''), -- Reasoning; most important when the terms are silent
    review_due_on    date NOT NULL, -- Approval lapses on this date, because terms change
    recorded_at      timestamptz NOT NULL DEFAULT now(), -- When it was entered
    CHECK (review_due_on > assessed_on),
    CHECK (decision = 'rejected' OR (automated_access <> 'prohibited' AND data_retention <> 'prohibited'))
);

-- @table ingestion_batches
-- @purpose One attempt to fetch one source: outcome, change detection, and pointer to the Bronze file.
-- @grain One row per run, source and attempt.
-- @history Moves forward only: running to stored, not_modified or failed; stored to loaded or failed. Never deleted. A retried fetch adds a row.
CREATE TABLE ingestion_batches (
    batch_id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key, for joins inside this database
    batch_key        uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(), -- Global identity, written into the Bronze file name and metadata; stays unique after a database restore, unlike batch_id
    run_id           bigint NOT NULL REFERENCES pipeline_runs, -- Owning run
    job_source_id    bigint NOT NULL REFERENCES job_sources, -- Source that was fetched
    attempt          smallint NOT NULL DEFAULT 1 CHECK (attempt >= 1), -- 1 for the first try within the run
    assessment_id    bigint NOT NULL REFERENCES source_permission_assessments, -- Approval in force at the fetch; filled in by trigger
    status           text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'stored', 'loaded', 'not_modified', 'failed')), -- stored = Bronze file is durable and awaits loading; loaded = Silver committed; not_modified = HTTP 304 or an identical payload hash
    started_at       timestamptz NOT NULL DEFAULT now(), -- Start time (UTC)
    finished_at      timestamptz, -- When the fetch ended; null while running
    loaded_at        timestamptz, -- When Silver was committed; null until loaded
    http_status      smallint, -- Last HTTP status; null for non-HTTP sources
    etag             text, -- Returned validator, sent as If-None-Match next time
    payload_sha256   text CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'), -- Hash of the full response body, for change detection
    payload_bytes    bigint CHECK (payload_bytes >= 0), -- Response size
    is_complete      boolean NOT NULL DEFAULT false, -- True when every page arrived; absence-based closure requires it
    records_fetched  integer CHECK (records_fetched >= 0), -- Records in the response, equal to the rows in the Bronze file
    records_accepted integer CHECK (records_accepted >= 0), -- Records that passed validation; set on load
    records_rejected integer CHECK (records_rejected >= 0), -- Records written to ingestion_rejects; set on load
    bronze_path      text UNIQUE, -- Parquet path relative to the data root; null when nothing new was stored
    bronze_sha256    text CHECK (bronze_sha256 ~ '^[0-9a-f]{64}$'), -- Hash of the Parquet file, so loss or damage is detectable
    error_class      text, -- Exception class on failure
    error_message    text, -- Failure summary; no payloads or secrets
    UNIQUE (run_id, job_source_id, attempt),
    CHECK ((status = 'running') = (finished_at IS NULL)),
    CHECK ((status = 'loaded') = (loaded_at IS NOT NULL)),
    CHECK ((bronze_path IS NULL) = (bronze_sha256 IS NULL)),
    CHECK (status NOT IN ('stored', 'loaded') OR (bronze_path IS NOT NULL AND payload_sha256 IS NOT NULL AND records_fetched IS NOT NULL)),
    CHECK (status <> 'loaded' OR (records_accepted IS NOT NULL AND records_rejected IS NOT NULL AND records_fetched = records_accepted + records_rejected)),
    CHECK (status <> 'failed' OR (error_class IS NOT NULL AND NOT is_complete))
);
CREATE INDEX ix_ingestion_batches_source_started ON ingestion_batches (job_source_id, started_at DESC); -- why: fetch the previous etag and hash for a source; per-source freshness

-- @table ingestion_rejects
-- @purpose Quarantine for malformed records, so bad input is visible and can be replayed from Bronze.
-- @grain One row per rejected Bronze record and stage.
-- @history Kept after resolution; resolved_at is set when a replay succeeds.
CREATE TABLE ingestion_rejects (
    reject_id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    batch_id         bigint NOT NULL REFERENCES ingestion_batches, -- Batch that delivered the record
    bronze_record_id text NOT NULL, -- Pointer to the raw record
    stage            text NOT NULL CHECK (stage IN ('parse', 'validate', 'normalize')), -- Where it failed
    error_class      text NOT NULL, -- Error category
    error_message    text NOT NULL, -- Field-level reason, without the payload
    rejected_at      timestamptz NOT NULL DEFAULT now(), -- Rejection time
    resolved_at      timestamptz, -- Set when a later replay succeeds
    UNIQUE (batch_id, bronze_record_id, stage)
);

-- =====================================================================================
-- @domain Jobs
-- =====================================================================================

-- @table role_categories
-- @purpose Configurable target categories. Synced from config; a new category needs no migration.
-- @grain One row per category.
-- @history Current state. Deactivated rather than deleted.
CREATE TABLE role_categories (
    role_category_key text PRIMARY KEY CHECK (role_category_key ~ '^[a-z0-9_]+$'), -- Stable key, e.g. data_engineer
    display_name      text NOT NULL UNIQUE, -- Label used in reports
    is_active         boolean NOT NULL DEFAULT true -- Whether new jobs are classified into it
);

-- @table job_listings
-- @purpose Canonical job opportunity: one row however many sources advertise it.
-- @grain One row per real-world opportunity.
-- @history Current resolved values only; every past value lives in job_listing_snapshots. Merged jobs stay as tombstones.
CREATE TABLE job_listings (
    job_id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    company_id          bigint NOT NULL REFERENCES companies, -- Employer
    title               text NOT NULL, -- Title from the winning source
    normalized_title    text NOT NULL, -- Expanded abbreviations, lowercased; used for blocking and classification
    role_category_key   text REFERENCES role_categories, -- Matched category; null = no rule matched
    seniority           text CHECK (seniority IN ('intern', 'entry', 'mid', 'senior', 'staff', 'principal', 'manager')), -- Parsed from the title; null = not stated
    employment_type     text CHECK (employment_type IN ('full_time', 'part_time', 'contract', 'temporary', 'internship')), -- Null = not stated
    workplace_type      text CHECK (workplace_type IN ('remote', 'hybrid', 'onsite')), -- Null = not stated
    salary_min          numeric(12,2) CHECK (salary_min >= 0), -- Lower bound as advertised
    salary_max          numeric(12,2) CHECK (salary_max >= 0), -- Upper bound as advertised
    salary_currency     char(3) CHECK (salary_currency ~ '^[A-Z]{3}$'), -- ISO 4217; amounts are never converted in v1
    salary_interval     text CHECK (salary_interval IN ('year', 'month', 'week', 'day', 'hour')), -- Pay period
    salary_basis        text CHECK (salary_basis IN ('structured', 'parsed_text')), -- Whether pay came from a source field or was parsed from prose
    salary_max_annual   numeric(14,2) GENERATED ALWAYS AS (salary_max * CASE salary_interval WHEN 'year' THEN 1 WHEN 'month' THEN 12 WHEN 'week' THEN 52 WHEN 'day' THEN 260 WHEN 'hour' THEN 2080 END) STORED, -- Upper bound annualized at 40 h x 52 w, for filtering and comparison
    posted_at           timestamptz, -- Posting date as reported; null when unavailable
    posted_at_basis     text CHECK (posted_at_basis IN ('first_published', 'created', 'last_published')), -- What posted_at means; the three ATS APIs report different events
    first_seen_at       timestamptz NOT NULL, -- When this system first discovered it
    closed_at           timestamptz, -- Set when every source listing is closed; null = open
    primary_snapshot_id bigint, -- Snapshot that supplied the description and most attributes
    merged_into_job_id  bigint REFERENCES job_listings, -- Survivor when this row was merged as a duplicate; null = active
    CHECK (salary_min <= salary_max),
    CHECK ((salary_min IS NULL AND salary_max IS NULL) OR (salary_currency IS NOT NULL AND salary_interval IS NOT NULL AND salary_basis IS NOT NULL)),
    CHECK ((posted_at IS NULL) = (posted_at_basis IS NULL)),
    CHECK (merged_into_job_id <> job_id)
);
CREATE INDEX ix_job_listings_company_title ON job_listings (company_id, normalized_title); -- why: dedup blocking; candidates are only compared within one company

-- @table job_locations
-- @purpose Locations of a job. One job is often advertised in several places.
-- @grain One row per job and location.
-- @history Current state, replaced with the canonical attributes; past values are in snapshots.
CREATE TABLE job_locations (
    job_id       bigint NOT NULL REFERENCES job_listings, -- Job
    location_key text NOT NULL, -- Normalized country|region|city, lowercased
    raw_text     text NOT NULL, -- Text as advertised
    city         text, -- Parsed city; null when not parseable
    region       text, -- State or province; null when not parseable
    country_code char(2) CHECK (country_code ~ '^[A-Z]{2}$'), -- ISO 3166-1; null when not parseable
    PRIMARY KEY (job_id, location_key)
);

-- @table source_listings
-- @purpose One advert as one source identifies it, mapped to its canonical job.
-- @grain One row per source and external id.
-- @history Mutable tracking state (last seen, misses, mapping). Content history is in job_listing_snapshots.
CREATE TABLE source_listings (
    source_listing_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    job_source_id      bigint NOT NULL REFERENCES job_sources, -- Source that advertises it
    external_id        text NOT NULL, -- Id assigned by the source; a hash of the canonical URL when the source has none
    job_id             bigint NOT NULL REFERENCES job_listings, -- Canonical job it currently maps to
    source_url         text, -- Link to the advert
    requisition_id     text, -- Employer requisition id; a matching signal, never a key on its own
    first_seen_at      timestamptz NOT NULL, -- First observation
    last_seen_at       timestamptz NOT NULL, -- Latest observation
    consecutive_misses smallint NOT NULL DEFAULT 0 CHECK (consecutive_misses >= 0), -- Complete fetches in a row that omitted it
    closed_at          timestamptz, -- Set when misses reach the threshold; cleared if it reappears
    UNIQUE (job_source_id, external_id),
    CHECK (last_seen_at >= first_seen_at)
);
CREATE INDEX ix_source_listings_job ON source_listings (job_id); -- why: find all adverts of a job, for survivorship and merges

-- @table job_listing_snapshots
-- @purpose What a source said, each time it changed. The audit trail behind every canonical value.
-- @grain One row per source listing, batch and normalizer version, written only on change.
-- @history Append-only; UPDATE, DELETE and TRUNCATE are rejected by trigger.
CREATE TABLE job_listing_snapshots (
    snapshot_id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    source_listing_id  bigint NOT NULL REFERENCES source_listings, -- Advert observed
    batch_id           bigint NOT NULL REFERENCES ingestion_batches, -- Batch that revealed the change; gives the Bronze file
    normalizer_version smallint NOT NULL CHECK (normalizer_version >= 1), -- Version of the parsing rules; replays with new rules add rows
    bronze_record_id   text, -- Exact raw record; null only for closed, where the evidence is absence
    change_type        text NOT NULL CHECK (change_type IN ('new', 'changed', 'closed', 'reopened', 'reprocessed')), -- Why the row exists
    observed_at        timestamptz NOT NULL, -- Collection time of the batch
    content_hash       text CHECK (content_hash ~ '^[0-9a-f]{64}$'), -- Hash of normalized business fields; excludes volatile fields such as updated_at
    title              text, -- Title as advertised
    company_name       text, -- Company name as advertised
    locations          text[], -- Locations as advertised; an array because a snapshot is read whole and never joined on location
    employment_type    text, -- Normalized employment type
    workplace_type     text, -- Normalized workplace type
    salary_min         numeric(12,2), -- Lower bound
    salary_max         numeric(12,2), -- Upper bound
    salary_currency    char(3), -- ISO 4217
    salary_interval    text, -- Pay period
    salary_basis       text, -- structured or parsed_text
    posted_at          timestamptz, -- Posting date as reported
    posted_at_basis    text, -- Meaning of posted_at for this source
    description_text   text, -- Description as plain text; markup is stripped because source HTML is untrusted
    UNIQUE (source_listing_id, batch_id, normalizer_version),
    CHECK ((change_type = 'closed') = (bronze_record_id IS NULL)),
    CHECK (change_type = 'closed' OR (title IS NOT NULL AND content_hash IS NOT NULL))
);
-- No (source_listing_id, observed_at) index: the unique constraint's index already serves that lookup. Measured in ADR-005.
ALTER TABLE job_listings ADD CONSTRAINT job_listings_primary_snapshot_id_fkey
    FOREIGN KEY (primary_snapshot_id) REFERENCES job_listing_snapshots;

-- @table job_match_candidates
-- @purpose Deduplication decisions, including uncertain pairs waiting for review.
-- @grain One row per source listing and candidate job.
-- @history Kept after the decision. A rejected pair is never proposed again.
CREATE TABLE job_match_candidates (
    match_id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    source_listing_id bigint NOT NULL REFERENCES source_listings, -- Advert being matched
    candidate_job_id  bigint NOT NULL REFERENCES job_listings, -- Existing job it may duplicate
    previous_job_id   bigint REFERENCES job_listings, -- Mapping before acceptance, so a merge can be undone
    method            text NOT NULL CHECK (method IN ('identifier', 'url', 'fuzzy', 'manual')), -- Rule that proposed the pair
    score             numeric(5,4) CHECK (score BETWEEN 0 AND 1), -- Similarity for fuzzy matches; null otherwise
    features          jsonb NOT NULL DEFAULT '{}', -- Per-signal values shown to the reviewer; shape varies by matcher version
    matcher_version   smallint NOT NULL, -- Version of the matching rules
    status            text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'accepted', 'rejected')), -- Decision state
    decided_by        text CHECK (decided_by IN ('system', 'user')), -- Who decided
    decided_at        timestamptz, -- When
    created_at        timestamptz NOT NULL DEFAULT now(), -- When proposed
    UNIQUE (source_listing_id, candidate_job_id),
    CHECK ((status = 'pending') = (decided_by IS NULL)),
    CHECK ((status = 'pending') = (decided_at IS NULL)),
    CHECK ((method = 'fuzzy') = (score IS NOT NULL))
);
CREATE INDEX ix_match_candidates_pending ON job_match_candidates (created_at) WHERE status = 'pending'; -- why: review queue; partial, so it stays tiny

-- =====================================================================================
-- @domain Skills and profile
-- =====================================================================================

-- @table skills
-- @purpose Canonical skill names. Aliases live in config/skills.yaml, where matching happens.
-- @grain One row per skill.
-- @history Current state. Never deleted once referenced.
CREATE TABLE skills (
    skill_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    skill_key    text NOT NULL UNIQUE CHECK (skill_key ~ '^[a-z0-9_]+$'), -- Stable key, e.g. apache_spark
    display_name text NOT NULL, -- Label used in reports
    category     text NOT NULL -- Grouping such as language, database, orchestration, cloud
);

-- @table job_skills
-- @purpose Requirements extracted from the current description.
-- @grain One row per job and skill.
-- @history Current state, replaced when the primary snapshot or ruleset changes. The values used for scoring are frozen in skill_gap_assessments.
CREATE TABLE job_skills (
    job_id          bigint NOT NULL REFERENCES job_listings, -- Job
    skill_id        bigint NOT NULL REFERENCES skills, -- Skill
    snapshot_id     bigint NOT NULL REFERENCES job_listing_snapshots, -- Description it was extracted from
    importance      text NOT NULL CHECK (importance IN ('required', 'preferred', 'unspecified')), -- From the section it appeared in; unspecified when no section was recognized
    min_proficiency smallint CHECK (min_proficiency BETWEEN 1 AND 4), -- Stated level; null when the advert gives none, which is common
    min_years       numeric(4,1) CHECK (min_years >= 0), -- Stated years for this skill; null when absent
    matched_text    text NOT NULL, -- Phrase that triggered the match, for explainability
    ruleset_version smallint NOT NULL, -- Version of the extraction rules
    PRIMARY KEY (job_id, skill_id)
);

-- @table profile_versions
-- @purpose Immutable versions of what the user can do: experience and, in user_skills, skills with evidence.
-- @grain One row per distinct profile.
-- @history Content is immutable, enforced by trigger. Returning to an old profile only updates activated_at.
CREATE TABLE profile_versions (
    profile_version_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    content_hash           text NOT NULL UNIQUE CHECK (content_hash ~ '^[0-9a-f]{64}$'), -- Hash of the validated content, so edits to comments or layout create no version
    is_sample              boolean NOT NULL, -- True for the shipped sample profile; reports label such results
    total_experience_years numeric(4,1) CHECK (total_experience_years >= 0), -- Overall experience; null = not provided
    created_at             timestamptz NOT NULL DEFAULT now(), -- First load
    activated_at           timestamptz NOT NULL DEFAULT now() -- Latest activation; the maximum is the current version
);

-- @table preference_versions
-- @purpose Immutable versions of what the user wants: targets, weight of each preference, hard filters.
-- @grain One row per distinct preference configuration.
-- @history Content is immutable, enforced by trigger. Returning to an old configuration only updates activated_at.
CREATE TABLE preference_versions (
    preference_version_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    content_hash          text NOT NULL UNIQUE CHECK (content_hash ~ '^[0-9a-f]{64}$'), -- Hash of the validated content
    is_sample             boolean NOT NULL, -- True for the shipped sample preferences; reports label such results
    config                jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'), -- Validated preferences; jsonb because it is always read whole. Contains salary targets, so it is never logged
    created_at            timestamptz NOT NULL DEFAULT now(), -- First load
    activated_at          timestamptz NOT NULL DEFAULT now() -- Latest activation; the maximum is the current version
);

-- @table user_skills
-- @purpose Skills claimed in one profile version, with evidence.
-- @grain One row per profile version and skill.
-- @history Immutable per version; a change creates a new profile version.
CREATE TABLE user_skills (
    profile_version_id bigint NOT NULL REFERENCES profile_versions, -- Profile version
    skill_id           bigint NOT NULL REFERENCES skills, -- Skill
    proficiency        smallint NOT NULL CHECK (proficiency BETWEEN 1 AND 4), -- 1 beginner, 2 intermediate, 3 advanced, 4 expert
    years              numeric(4,1) CHECK (years >= 0), -- Years of use; null = not provided
    evidence           text, -- Project, job or certificate that demonstrates it; null = claimed without evidence
    PRIMARY KEY (profile_version_id, skill_id)
);

-- =====================================================================================
-- @domain Evaluation
-- =====================================================================================

-- @table scoring_config_versions
-- @purpose Immutable versions of how evidence becomes a score: qualification weights, importance weights, credit rules, score split.
-- @grain One row per distinct scoring configuration.
-- @history Content is immutable, enforced by trigger. Returning to an old configuration only updates activated_at.
CREATE TABLE scoring_config_versions (
    scoring_config_version_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    content_hash              text NOT NULL UNIQUE CHECK (content_hash ~ '^[0-9a-f]{64}$'), -- Hash of the validated content
    config                    jsonb NOT NULL CHECK (jsonb_typeof(config) = 'object'), -- Validated scoring configuration; jsonb because it is always read whole
    created_at                timestamptz NOT NULL DEFAULT now(), -- First load
    activated_at              timestamptz NOT NULL DEFAULT now() -- Latest activation; the maximum is the current version
);

-- @table job_evaluations
-- @purpose Scores for one job, with a reference to every input that produced them.
-- @grain One row per job, snapshot, profile, preferences, scoring configuration and ruleset version.
-- @history Append-only; UPDATE, DELETE and TRUNCATE are rejected by trigger. Changing any input adds a row and keeps the earlier score.
CREATE TABLE job_evaluations (
    evaluation_id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    job_id                    bigint NOT NULL REFERENCES job_listings, -- Job evaluated
    snapshot_id               bigint NOT NULL REFERENCES job_listing_snapshots, -- Job content evaluated
    profile_version_id        bigint NOT NULL REFERENCES profile_versions, -- Skills and experience used
    preference_version_id     bigint NOT NULL REFERENCES preference_versions, -- Preferences, preference weights and hard filters used
    scoring_config_version_id bigint NOT NULL REFERENCES scoring_config_versions, -- Scoring weights and credit rules used
    ruleset_version           smallint NOT NULL CHECK (ruleset_version >= 1), -- Version of the extraction and scoring code, for changes no configuration captures
    run_id                    bigint NOT NULL REFERENCES pipeline_runs, -- Run that produced it
    evaluated_at              timestamptz NOT NULL DEFAULT now(), -- Evaluation time
    filter_outcome            text NOT NULL CHECK (filter_outcome IN ('passed', 'excluded', 'unknown')), -- unknown = a filter could not be checked; the job is kept and flagged
    preference_score          numeric(5,2) CHECK (preference_score BETWEEN 0 AND 100), -- Null when no preference dimension could be assessed
    preference_coverage       numeric(4,3) NOT NULL CHECK (preference_coverage BETWEEN 0 AND 1), -- Share of preference weight backed by known data
    qualification_score       numeric(5,2) CHECK (qualification_score BETWEEN 0 AND 100), -- Null when no requirement was extracted; never defaulted
    qualification_coverage    numeric(4,3) NOT NULL CHECK (qualification_coverage BETWEEN 0 AND 1), -- Share of qualification weight backed by known data
    preference_weight         numeric(4,3) NOT NULL CHECK (preference_weight BETWEEN 0 AND 1), -- Normalized weight used; copied from the scoring configuration so a score can be checked in SQL
    qualification_weight      numeric(4,3) NOT NULL CHECK (qualification_weight BETWEEN 0 AND 1), -- Normalized weight used
    overall_score             numeric(5,2) CHECK (overall_score BETWEEN 0 AND 100), -- Weighted ranking; null when either score is null
    UNIQUE (job_id, snapshot_id, profile_version_id, preference_version_id, scoring_config_version_id, ruleset_version),
    CHECK (preference_weight + qualification_weight = 1),
    CHECK ((overall_score IS NULL) = (preference_score IS NULL OR qualification_score IS NULL)),
    CHECK ((preference_score IS NULL) = (preference_coverage = 0)),
    CHECK ((qualification_score IS NULL) = (qualification_coverage = 0))
);
CREATE INDEX ix_evaluations_ranking ON job_evaluations (profile_version_id, preference_version_id, scoring_config_version_id, ruleset_version, overall_score DESC NULLS LAST); -- why: ranked job list for the current configuration

-- @table job_evaluation_details
-- @purpose Why a job got its scores: one line per filter and scored dimension.
-- @grain One row per evaluation, component and dimension.
-- @history Written once with its evaluation; protected by the same trigger.
CREATE TABLE job_evaluation_details (
    evaluation_id bigint NOT NULL REFERENCES job_evaluations, -- Evaluation explained
    component     text NOT NULL CHECK (component IN ('filter', 'preference', 'qualification')), -- Which part of the evaluation
    dimension     text NOT NULL, -- e.g. salary, location, experience_years. Individual skills are in skill_gap_assessments
    outcome       text NOT NULL CHECK (outcome IN ('met', 'partial', 'unmet', 'unknown')), -- Result
    score         numeric(5,4) CHECK (score BETWEEN 0 AND 1), -- Sub-score; null for filters and unknowns
    weight        numeric(6,4) CHECK (weight >= 0), -- Configured weight; null for filters
    explanation   text NOT NULL, -- Sentence comparing the wanted and actual values
    PRIMARY KEY (evaluation_id, component, dimension),
    CHECK ((component = 'filter') = (weight IS NULL)),
    CHECK ((component = 'filter' OR outcome = 'unknown') = (score IS NULL))
);

-- @table skill_gap_assessments
-- @purpose Requirement-by-requirement comparison with the user's skills.
-- @grain One row per evaluation and required or preferred skill.
-- @history Written once with its evaluation; protected by the same trigger.
CREATE TABLE skill_gap_assessments (
    evaluation_id        bigint NOT NULL REFERENCES job_evaluations, -- Evaluation it belongs to
    skill_id             bigint NOT NULL REFERENCES skills, -- Skill compared
    importance           text NOT NULL CHECK (importance IN ('required', 'preferred', 'unspecified')), -- Kept apart from gap_type: a preferred skill can also be missing
    required_proficiency smallint NOT NULL CHECK (required_proficiency BETWEEN 1 AND 4), -- Level compared against
    is_level_assumed     boolean NOT NULL, -- True when the advert gave no level and the configured default was used
    user_proficiency     smallint CHECK (user_proficiency BETWEEN 1 AND 4), -- Null when the skill is not in the profile
    has_evidence         boolean NOT NULL, -- Whether the profile cites evidence
    gap_type             text NOT NULL CHECK (gap_type IN ('met', 'missing', 'insufficient_proficiency', 'no_evidence')), -- First gap that applies, in the order missing, insufficient_proficiency, no_evidence
    credit               numeric(5,4) NOT NULL CHECK (credit BETWEEN 0 AND 1), -- Credit earned; 1 = fully met, 0 = missing
    weight               numeric(6,4) NOT NULL CHECK (weight >= 0), -- Weight from importance
    PRIMARY KEY (evaluation_id, skill_id),
    CHECK ((gap_type = 'missing') = (user_proficiency IS NULL)),
    CHECK ((gap_type = 'met') = (credit = 1)),
    CHECK (gap_type <> 'missing' OR (credit = 0 AND NOT has_evidence)),
    CHECK (gap_type <> 'no_evidence' OR NOT has_evidence),
    CHECK ((gap_type = 'insufficient_proficiency') = (user_proficiency IS NOT NULL AND user_proficiency < required_proficiency))
);

-- =====================================================================================
-- @domain Applications
-- =====================================================================================

-- @table application_statuses
-- @purpose Valid statuses and their properties. Rows, not a CHECK, because statuses carry attributes.
-- @grain One row per status.
-- @history Seeded by migration.
CREATE TABLE application_statuses (
    status      text PRIMARY KEY, -- Status key
    stage_order smallint NOT NULL UNIQUE, -- Position in the funnel
    is_initial  boolean NOT NULL, -- Whether an application may start here
    is_terminal boolean NOT NULL -- Whether it ends the application
);

-- @table application_status_transitions
-- @purpose Allowed status changes, enforced by trigger.
-- @grain One row per allowed pair.
-- @history Seeded by migration.
CREATE TABLE application_status_transitions (
    from_status text NOT NULL REFERENCES application_statuses, -- Current status
    to_status   text NOT NULL REFERENCES application_statuses, -- Allowed next status
    PRIMARY KEY (from_status, to_status),
    CHECK (from_status <> to_status)
);

-- @table resumes
-- @purpose Resume versions. Stores a path and hash, never the content.
-- @grain One row per resume file version.
-- @history Identity columns are immutable; DELETE is rejected by trigger.
CREATE TABLE resumes (
    resume_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    label          text NOT NULL, -- Resume family, e.g. data-engineer
    version_number integer NOT NULL CHECK (version_number >= 1), -- Version within the label
    file_path      text NOT NULL, -- Path under the private data folder; never logged
    file_sha256    text NOT NULL UNIQUE CHECK (file_sha256 ~ '^[0-9a-f]{64}$'), -- Detects edits to a registered file
    notes          text, -- What changed
    created_at     timestamptz NOT NULL DEFAULT now(), -- Registration time
    UNIQUE (label, version_number)
);

-- @table applications
-- @purpose A job the user decided to pursue. Created on save, not on discovery.
-- @grain One row per pursuit of a job; reapplying after a terminal status creates another.
-- @history current_status is a cache of the latest event, writable only by the event trigger.
CREATE TABLE applications (
    application_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    job_id         bigint NOT NULL REFERENCES job_listings, -- Job pursued
    resume_id      bigint REFERENCES resumes, -- Resume version used; null until chosen
    current_status text REFERENCES application_statuses, -- Latest status. Null only inside the creating transaction, checked at commit
    created_at     timestamptz NOT NULL DEFAULT now() -- When the job was saved
);
CREATE UNIQUE INDEX ux_applications_active_job ON applications (job_id)
    WHERE current_status IS NULL OR current_status NOT IN ('rejected', 'withdrawn', 'closed', 'not_pursued'); -- why: at most one active application per job, while still allowing a later reapplication

-- @table application_events
-- @purpose Everything that happened to an application: status changes, interviews, notes.
-- @grain One row per event.
-- @history Append-only; UPDATE, DELETE and TRUNCATE are rejected by trigger. Mistakes are fixed with a correction event.
CREATE TABLE application_events (
    event_id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    application_id  bigint NOT NULL REFERENCES applications, -- Application
    event_type      text NOT NULL CHECK (event_type IN ('status_change', 'interview', 'follow_up', 'note')), -- Kind of event; an application can have many interviews
    previous_status text REFERENCES application_statuses, -- Status before; filled in by the trigger
    new_status      text REFERENCES application_statuses, -- Status after; set only for status_change
    occurred_at     timestamptz NOT NULL, -- When it happened, which may be before it was recorded
    recorded_at     timestamptz NOT NULL DEFAULT now(), -- When it was entered
    event_source    text NOT NULL CHECK (event_source IN ('user', 'system', 'correction')), -- Who recorded it; correction bypasses the transition rules and needs notes
    scheduled_for   timestamptz, -- Date of an interview or follow-up
    details         jsonb NOT NULL DEFAULT '{}', -- Type-specific fields such as interview round; validated by Pydantic
    notes           text, -- Free text; never logged
    CHECK ((event_type = 'status_change') = (new_status IS NOT NULL)),
    CHECK (event_source <> 'correction' OR notes IS NOT NULL),
    CHECK (new_status <> 'applied' OR event_source IN ('user', 'correction'))
);
CREATE INDEX ix_application_events_timeline ON application_events (application_id, occurred_at); -- why: timeline of one application

-- =====================================================================================
-- @domain Monitoring
-- =====================================================================================

-- @table pipeline_metrics
-- @purpose Operational measurements captured on every run. Curated benchmarks go to docs/metrics instead.
-- @grain One row per run, metric and label set.
-- @history Append-only by convention.
CREATE TABLE pipeline_metrics (
    measurement_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    run_id         bigint NOT NULL REFERENCES pipeline_runs, -- Run measured
    metric_key     text NOT NULL, -- Must exist in docs/metrics/metrics_catalog.csv; checked by a test
    value          double precision NOT NULL, -- Measured value
    unit           text NOT NULL, -- Unit from the catalog
    labels         jsonb NOT NULL DEFAULT '{}', -- Dimensions such as stage or source
    recorded_at    timestamptz NOT NULL DEFAULT now() -- Measurement time
);
CREATE INDEX ix_pipeline_metrics_key_time ON pipeline_metrics (metric_key, recorded_at); -- why: trend of one metric over time

-- @table data_quality_results
-- @purpose Outcome of every quality check, including the ones that pass.
-- @grain One row per run, check and dataset.
-- @history Append-only by convention.
CREATE TABLE data_quality_results (
    result_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    run_id         bigint NOT NULL REFERENCES pipeline_runs, -- Run that executed the check
    check_name     text NOT NULL, -- Check identifier
    layer          text NOT NULL CHECK (layer IN ('bronze', 'silver', 'gold')), -- Layer checked
    dataset        text NOT NULL, -- Table or file set checked
    severity       text NOT NULL CHECK (severity IN ('warn', 'error')), -- error stops downstream stages
    status         text NOT NULL CHECK (status IN ('passed', 'failed')), -- Result
    rows_checked   bigint NOT NULL CHECK (rows_checked >= 0), -- Rows examined
    rows_failed    bigint NOT NULL CHECK (rows_failed >= 0), -- Rows violating the rule
    threshold      double precision, -- Allowed failure ratio; null = none allowed
    checked_at     timestamptz NOT NULL DEFAULT now(), -- Check time
    UNIQUE (run_id, check_name, dataset),
    CHECK (rows_failed <= rows_checked)
);

-- @table ai_invocations
-- @purpose Manual log of optional AI-assisted work. No pipeline code writes here.
-- @grain One row per logged use.
-- @history Append-only by convention.
CREATE TABLE ai_invocations (
    invocation_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, -- Surrogate key
    occurred_at   timestamptz NOT NULL, -- When it was used
    purpose       text NOT NULL, -- What it was used for
    tool          text NOT NULL, -- Tool used, e.g. Claude Code
    model         text, -- Model, when known
    input_tokens  bigint CHECK (input_tokens >= 0), -- Only when the tool reported it
    output_tokens bigint CHECK (output_tokens >= 0), -- Only when the tool reported it
    usage_source  text CHECK (usage_source = 'tool_reported'), -- Provenance of token counts; estimates are not accepted
    notes         text, -- Free text
    CHECK ((input_tokens IS NULL AND output_tokens IS NULL) OR usage_source IS NOT NULL)
);

-- =====================================================================================
-- Seed data for the application lifecycle
-- =====================================================================================

INSERT INTO application_statuses (status, stage_order, is_initial, is_terminal) VALUES
    ('saved',           1, true,  false),
    ('resume_prepared', 2, false, false),
    ('applied',         3, true,  false),
    ('interview',       4, false, false),
    ('offer',           5, false, false),
    ('rejected',        6, false, true),
    ('withdrawn',       7, false, true),
    ('closed',          8, false, true),
    ('not_pursued',     9, false, true);

INSERT INTO application_status_transitions (from_status, to_status) VALUES
    ('saved', 'resume_prepared'), ('saved', 'applied'), ('saved', 'closed'), ('saved', 'not_pursued'),
    ('resume_prepared', 'applied'), ('resume_prepared', 'closed'), ('resume_prepared', 'not_pursued'),
    ('applied', 'interview'), ('applied', 'offer'), ('applied', 'rejected'), ('applied', 'withdrawn'), ('applied', 'closed'),
    ('interview', 'offer'), ('interview', 'rejected'), ('interview', 'withdrawn'), ('interview', 'closed'),
    ('offer', 'rejected'), ('offer', 'withdrawn'), ('offer', 'closed');

-- =====================================================================================
-- Triggers: history protection, collection permission, batch states and lifecycle rules
-- =====================================================================================

CREATE FUNCTION reject_history_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% on % is not allowed: history is append-only', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'restrict_violation';
END $$;

CREATE TRIGGER trg_snapshots_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON job_listing_snapshots
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER trg_evaluations_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON job_evaluations
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER trg_evaluation_details_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON job_evaluation_details
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER trg_skill_gaps_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON skill_gap_assessments
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER trg_application_events_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON application_events
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER trg_resumes_immutable BEFORE UPDATE OF label, version_number, file_sha256 OR DELETE OR TRUNCATE ON resumes
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();

CREATE TRIGGER trg_permission_assessments_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON source_permission_assessments
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER trg_user_skills_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON user_skills
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
-- Only activated_at may change on a version, which records a return to an earlier configuration.
CREATE TRIGGER trg_profile_versions_immutable
    BEFORE UPDATE OF profile_version_id, content_hash, is_sample, total_experience_years, created_at OR DELETE OR TRUNCATE ON profile_versions
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER trg_preference_versions_immutable
    BEFORE UPDATE OF preference_version_id, content_hash, is_sample, config, created_at OR DELETE OR TRUNCATE ON preference_versions
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();
CREATE TRIGGER trg_scoring_config_versions_immutable
    BEFORE UPDATE OF scoring_config_version_id, content_hash, config, created_at OR DELETE OR TRUNCATE ON scoring_config_versions
    FOR EACH STATEMENT EXECUTE FUNCTION reject_history_change();

-- A source may be collected only while its latest assessment approves it and is not overdue.
CREATE FUNCTION current_source_approval(p_job_source_id bigint) RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN decision = 'approved' AND review_due_on > current_date THEN assessment_id END
    FROM source_permission_assessments WHERE job_source_id = p_job_source_id ORDER BY assessment_id DESC LIMIT 1
$$;

CREATE FUNCTION require_source_approval() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.is_enabled AND current_source_approval(NEW.job_source_id) IS NULL THEN
        RAISE EXCEPTION 'source % cannot be enabled without a current approved permission assessment', NEW.source_key
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_job_sources_need_approval BEFORE INSERT OR UPDATE OF is_enabled ON job_sources
    FOR EACH ROW EXECUTE FUNCTION require_source_approval();

CREATE FUNCTION disable_rejected_source() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE job_sources SET is_enabled = false WHERE job_source_id = NEW.job_source_id AND is_enabled;
    RETURN NULL;
END $$;

CREATE TRIGGER trg_permission_assessments_disable AFTER INSERT ON source_permission_assessments
    FOR EACH ROW WHEN (NEW.decision = 'rejected') EXECUTE FUNCTION disable_rejected_source();

-- Checked again for every batch, because an approval can lapse while a source stays enabled.
CREATE FUNCTION prepare_ingestion_batch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.assessment_id := current_source_approval(NEW.job_source_id);
    IF NEW.assessment_id IS NULL OR NOT (SELECT is_enabled FROM job_sources WHERE job_source_id = NEW.job_source_id) THEN
        RAISE EXCEPTION 'source % may not be collected: it is disabled or has no current approved assessment', NEW.job_source_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_ingestion_batches_prepare BEFORE INSERT ON ingestion_batches
    FOR EACH ROW EXECUTE FUNCTION prepare_ingestion_batch();

-- Batches only move forward, and a stored Bronze file is never swapped for another.
CREATE FUNCTION guard_ingestion_batch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status <> OLD.status AND (OLD.status, NEW.status) NOT IN (
        ('running', 'stored'), ('running', 'not_modified'), ('running', 'failed'), ('stored', 'loaded'), ('stored', 'failed')
    ) THEN
        RAISE EXCEPTION 'invalid batch transition % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
    END IF;
    IF (NEW.batch_key, NEW.run_id, NEW.job_source_id, NEW.attempt, NEW.assessment_id)
           IS DISTINCT FROM (OLD.batch_key, OLD.run_id, OLD.job_source_id, OLD.attempt, OLD.assessment_id)
       OR OLD.bronze_path IS NOT NULL AND (NEW.bronze_path, NEW.bronze_sha256, NEW.payload_sha256, NEW.records_fetched)
           IS DISTINCT FROM (OLD.bronze_path, OLD.bronze_sha256, OLD.payload_sha256, OLD.records_fetched) THEN
        RAISE EXCEPTION 'identity and Bronze reference of batch % cannot change', OLD.batch_id USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_ingestion_batches_guard BEFORE UPDATE ON ingestion_batches
    FOR EACH ROW EXECUTE FUNCTION guard_ingestion_batch();

-- The event insert is the only write path for status: it validates, then updates the cached column.
CREATE FUNCTION apply_application_event() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    v_current text;
BEGIN
    SELECT current_status INTO v_current FROM applications
        WHERE application_id = NEW.application_id FOR UPDATE;

    IF NEW.previous_status IS NOT NULL AND NEW.previous_status IS DISTINCT FROM v_current THEN
        RAISE EXCEPTION 'stale status for application %: expected %, found %',
            NEW.application_id, NEW.previous_status, v_current USING ERRCODE = 'serialization_failure';
    END IF;
    NEW.previous_status := v_current;

    IF NEW.event_type <> 'status_change' THEN
        RETURN NEW;
    END IF;

    IF v_current IS NULL THEN
        IF NOT EXISTS (SELECT 1 FROM application_statuses WHERE status = NEW.new_status AND is_initial) THEN
            RAISE EXCEPTION 'an application cannot start as %', NEW.new_status USING ERRCODE = 'check_violation';
        END IF;
    ELSIF NEW.event_source <> 'correction' AND NOT EXISTS (
        SELECT 1 FROM application_status_transitions WHERE from_status = v_current AND to_status = NEW.new_status
    ) THEN
        RAISE EXCEPTION 'invalid transition % -> %', v_current, NEW.new_status USING ERRCODE = 'check_violation';
    END IF;

    UPDATE applications SET current_status = NEW.new_status WHERE application_id = NEW.application_id;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_application_events_apply BEFORE INSERT ON application_events
    FOR EACH ROW EXECUTE FUNCTION apply_application_event();

CREATE FUNCTION guard_application_status() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.current_status IS NOT NULL
       OR TG_OP = 'UPDATE' AND NEW.current_status IS DISTINCT FROM OLD.current_status AND pg_trigger_depth() < 2 THEN
        RAISE EXCEPTION 'current_status is set by inserting an application_events row' USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_applications_guard_status BEFORE INSERT OR UPDATE ON applications
    FOR EACH ROW EXECUTE FUNCTION guard_application_status();

CREATE FUNCTION require_initial_event() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM applications WHERE application_id = NEW.application_id AND current_status IS NULL) THEN
        RAISE EXCEPTION 'application % was created without an initial status event', NEW.application_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END $$;

CREATE CONSTRAINT TRIGGER trg_applications_need_event AFTER INSERT ON applications
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION require_initial_event();

-- =====================================================================================
-- Views
-- =====================================================================================

-- Seven-stage lifecycle from the brief. Discovered and Evaluated are derived, so they cannot drift.
CREATE VIEW v_opportunity_stage AS
SELECT
    j.job_id,
    a.application_id,
    COALESCE(
        a.current_status,
        CASE WHEN EXISTS (SELECT 1 FROM job_evaluations e WHERE e.job_id = j.job_id) THEN 'evaluated' ELSE 'discovered' END
    ) AS stage
FROM job_listings j
LEFT JOIN LATERAL (
    SELECT application_id, current_status FROM applications
    WHERE applications.job_id = j.job_id ORDER BY application_id DESC LIMIT 1
) a ON true
WHERE j.merged_into_job_id IS NULL;

-- The only list of sources a scheduled run may read.
CREATE VIEW v_collectable_sources AS
SELECT s.job_source_id, s.source_key, s.source_type, s.company_id, s.lists_all_open, s.precedence, a.assessment_id, a.conditions, a.review_due_on
FROM job_sources s
JOIN source_permission_assessments a ON a.assessment_id = current_source_approval(s.job_source_id)
WHERE s.is_enabled;

-- Validity ranges computed from append-only rows. For replays, the newest normalizer version of a batch wins.
CREATE VIEW v_listing_history AS
SELECT
    s.snapshot_id, s.source_listing_id, s.change_type, s.title, s.salary_min, s.salary_max,
    s.observed_at AS valid_from,
    LEAD(s.observed_at) OVER (PARTITION BY s.source_listing_id ORDER BY s.observed_at, s.batch_id) AS valid_to
FROM job_listing_snapshots s
WHERE s.normalizer_version = (
    SELECT max(n.normalizer_version) FROM job_listing_snapshots n
    WHERE n.source_listing_id = s.source_listing_id AND n.batch_id = s.batch_id
);
