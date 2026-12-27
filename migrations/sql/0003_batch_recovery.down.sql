REVOKE USAGE ON SEQUENCE job_listings_job_id_seq FROM engine_app;

-- Both functions as in 0001.
CREATE OR REPLACE FUNCTION guard_ingestion_batch() RETURNS trigger LANGUAGE plpgsql AS $$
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

CREATE OR REPLACE FUNCTION prepare_ingestion_batch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    NEW.assessment_id := current_source_approval(NEW.job_source_id);
    IF NEW.assessment_id IS NULL OR NOT (SELECT is_enabled FROM job_sources WHERE job_source_id = NEW.job_source_id) THEN
        RAISE EXCEPTION 'source % may not be collected: it is disabled or has no current approved assessment', NEW.job_source_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END $$;

DROP FUNCTION source_approval_at(bigint, timestamptz);
-- Fails, and rolls everything back, when recreated batches share an attempt number. That data has no place in the old schema.
DROP INDEX ux_ingestion_batches_attempt;
ALTER TABLE ingestion_batches ADD UNIQUE (run_id, job_source_id, attempt);
ALTER TABLE ingestion_batches DROP COLUMN recovered_at;
