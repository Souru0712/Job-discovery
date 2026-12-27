-- Migration 0003: lets recovery recreate the row of a batch from its Bronze file after a database restore (ADR-011),
-- and grants the sequence that the bulk load needs (ADR-015).

-- @column ingestion_batches.recovered_at When the row was recreated from the Bronze file, because the database was restored from an older backup; null for a normal batch. run_id is then the recovery run
ALTER TABLE ingestion_batches ADD COLUMN recovered_at timestamptz;
-- Without a file nothing was collected yet, so a new fetch cannot use this to get around the approval check.
ALTER TABLE ingestion_batches ADD CONSTRAINT ingestion_batches_recovered_has_file CHECK (recovered_at IS NULL OR bronze_path IS NOT NULL);

-- One recovery run can recreate many batches of a source that all have attempt 1.
ALTER TABLE ingestion_batches DROP CONSTRAINT ingestion_batches_run_id_job_source_id_attempt_key;
CREATE UNIQUE INDEX ux_ingestion_batches_attempt ON ingestion_batches (run_id, job_source_id, attempt) WHERE recovered_at IS NULL; -- why: one row per run, source and attempt

-- Approval that was in force at a moment in the past, as far as this database still knows.
CREATE FUNCTION source_approval_at(p_job_source_id bigint, p_at timestamptz) RETURNS bigint LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN decision = 'approved' AND review_due_on > (p_at AT TIME ZONE 'UTC')::date THEN assessment_id END
    FROM source_permission_assessments
    WHERE job_source_id = p_job_source_id AND recorded_at <= p_at ORDER BY assessment_id DESC LIMIT 1
$$;

-- A recreated row collects nothing, so a source that was disabled since does not matter. It still needs an approval:
-- the one in force when the data was collected or, if the restore lost that one, the current one.
CREATE OR REPLACE FUNCTION prepare_ingestion_batch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.recovered_at IS NOT NULL THEN
        NEW.assessment_id := COALESCE(source_approval_at(NEW.job_source_id, NEW.started_at), current_source_approval(NEW.job_source_id));
        IF NEW.assessment_id IS NULL THEN
            RAISE EXCEPTION 'batch of source % cannot be recreated: no approved assessment covers it', NEW.job_source_id
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END IF;
    NEW.assessment_id := current_source_approval(NEW.job_source_id);
    IF NEW.assessment_id IS NULL OR NOT (SELECT is_enabled FROM job_sources WHERE job_source_id = NEW.job_source_id) THEN
        RAISE EXCEPTION 'source % may not be collected: it is disabled or has no current approved assessment', NEW.job_source_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

-- As in 0001, plus started_at and recovered_at: the load order of batches depends on started_at.
CREATE OR REPLACE FUNCTION guard_ingestion_batch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status <> OLD.status AND (OLD.status, NEW.status) NOT IN (
        ('running', 'stored'), ('running', 'not_modified'), ('running', 'failed'), ('stored', 'loaded'), ('stored', 'failed')
    ) THEN
        RAISE EXCEPTION 'invalid batch transition % -> %', OLD.status, NEW.status USING ERRCODE = 'check_violation';
    END IF;
    IF (NEW.batch_key, NEW.run_id, NEW.job_source_id, NEW.attempt, NEW.assessment_id, NEW.started_at, NEW.recovered_at)
           IS DISTINCT FROM (OLD.batch_key, OLD.run_id, OLD.job_source_id, OLD.attempt, OLD.assessment_id, OLD.started_at, OLD.recovered_at)
       OR OLD.bronze_path IS NOT NULL AND (NEW.bronze_path, NEW.bronze_sha256, NEW.payload_sha256, NEW.records_fetched)
           IS DISTINCT FROM (OLD.bronze_path, OLD.bronze_sha256, OLD.payload_sha256, OLD.records_fetched) THEN
        RAISE EXCEPTION 'identity and Bronze reference of batch % cannot change', OLD.batch_id USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END $$;

-- The load numbers new jobs before inserting them, so that adverts can refer to them.
GRANT USAGE ON SEQUENCE job_listings_job_id_seq TO engine_app;
