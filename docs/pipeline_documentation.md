# Pipeline and data contracts

Status: approved 2026-12-26. Built so far, in Phase 3: `recover_batches`, the Bronze contract, and collecting and loading a CSV file. Everything else on this page is a design.

| Stage | State |
|---|---|
| recover_batches | Built |
| fetch | CSV files only. No external source |
| load_silver | Built for CSV: validate, normalize, snapshot, quarantine |
| detect_closures, deduplicate, extract_skills, evaluate and everything after | Not built. Each advert has its own job until deduplication exists |

## Stage dependencies

```mermaid
flowchart TD
    A["sync_config<br/>sources, categories, skills,<br/>profile, preferences, scoring"] --> R["recover_batches"] --> B["fetch<br/>one task per source"]
    B --> C["load_silver<br/>validate, normalize, snapshot"]
    C --> D["detect_closures<br/>complete batches only"]
    D --> E["deduplicate"]
    E --> F["extract_skills"]
    F --> G["evaluate<br/>new or changed inputs only"]
    G --> Q{"quality checks"}
    Q -- pass --> H["export_silver"]
    Q -- error --> X["run fails<br/>previous Gold stays"]
    H --> I["dbt build"]
    I --> J["publish<br/>Gold Parquet, Excel, CSV"]
    J --> K["record metrics"]
    X --> K
```

`fetch` runs up to five sources at a time. PostgreSQL stages run one source at a time, which removes races when two sources advertise the same job. Metrics are recorded for failed runs too.

## End-to-end flow of one job

```mermaid
sequenceDiagram
    participant S as Source API
    participant I as Ingestion
    participant B as Bronze
    participant P as Processing
    participant D as PostgreSQL
    I->>D: read previous ETag, open batch (refused without approval)
    I->>S: GET with If-None-Match
    alt not modified
        S-->>I: 304
        I->>D: close batch, refresh last_seen_at
    else changed
        S-->>I: 200 with payload
        I->>B: write file with batch metadata, then rename
        I->>D: mark stored: path, hashes, row count
        P->>B: read batch
        P->>P: validate, normalize, hash
        P->>D: one transaction: adverts, snapshots, rejects, counts, mark loaded
        P->>D: match, extract skills, evaluate
    end
```

Bronze is written before PostgreSQL. If the load fails, the raw data is already safe and the batch stays `stored` until a load succeeds. Before each fetch stage, `recover_batches` settles whatever an interrupted run left behind. Each failure point and its recovery is listed in [ADR-011](decisions/ADR-011-bronze-postgres-consistency.md).

## Idempotency

| Stage | Key | On repeat |
|---|---|---|
| recover_batches | batch_key | Settled batches are skipped |
| fetch | hash of the response; run, source, attempt | The same content as last time ends as `not_modified`; a failed attempt adds a row |
| load_silver | batch state `stored`, checked under a row lock; source and external id | A batch loads once. Out of order it is refused |
| deduplicate | advert, candidate job | Existing decision is kept |
| extract_skills | job, skill | Rows for the job are replaced |
| evaluate | job, snapshot, profile, preference, scoring and ruleset versions | Skipped |
| export, dbt, publish | logical date | Output is replaced as a whole |

## Bronze contract

Location: `data/bronze/source_type=<type>/dt=<YYYY-MM-DD>/<board>__<batch_key>__<hash>.parquet`, compressed with zstd. `dt` is the UTC collection date, and `hash` the first 16 characters of the file's own SHA-256. Files are never modified or replaced. While a file is being written its name ends in `.tmp`.

| Column | Type | Null | Meaning |
|---|---|---|---|
| bronze_record_id | string | no | `<batch_key>:<position in response>` |
| batch_key | string | no | Matches `ingestion_batches`; also valid after a database restore |
| source_key | string | no | For example `greenhouse:acme` |
| external_id | string | yes | Null when the record has none; it is then rejected in Silver |
| source_url | string | yes | Link to the advert |
| collected_at | timestamp, UTC | no | Start of the batch by the database clock; also the order in which batches load |
| posted_at_raw | string | yes | Source value, uninterpreted |
| payload_json | string | no | The record as sent |
| schema_version | int32 | no | Version of this contract |

File metadata repeats what recovery needs without the database: `batch_key`, `source_key`, `attempt`, `collected_at`, `payload_sha256`, `payload_bytes`, `etag`, `is_complete`, `records` and `schema_version`.

`payload_json` preserves content, not bytes: the response is split into records and re-serialized without changing keys, order or values. The hash of the original response is kept in `ingestion_batches.payload_sha256`.

Bronze accepts anything that can be split into records. It validates nothing about the content, because rejecting data here would lose it.

## Silver contract

Silver lives in PostgreSQL and is exported to Parquet for analysis. A record enters only if it has a non-empty external id, title and company. Everything else may be null, and null always means "not stated".

| Field | Greenhouse | Lever | Ashby |
|---|---|---|---|
| external id | `id` | `id` | `id` |
| title | `title` | `text` | `title` |
| requisition id | `requisition_id` | not provided | not provided |
| locations | `location.name`, `offices` | `categories.allLocations` | `location`, `secondaryLocations` |
| workplace type | parsed from text | `workplaceType` | `workplaceType` |
| employment type | parsed from text | `categories.commitment` | `employmentType` |
| salary | parsed from text | `salaryRange` | `compensation` |
| posted date | `first_published` | `createdAt` | `publishedAt` |
| `posted_at_basis` | `first_published` | `created` | `last_published` |
| description | `content` (HTML) | `descriptionPlain`, `lists`, `additionalPlain` | `descriptionPlain` |

The CSV format is in [csv_import.md](csv_import.md). Field names of the external sources were checked against live responses on 2026-12-26. Greenhouse `first_published` in the list response, Lever `createdAt` and Ashby `id` are returned but not documented there, so the adapters must tolerate their absence. Ashby's date is the *latest* publication, so job age is not comparable across sources without `posted_at_basis`.

Export: `data/silver/<table>/dt=<logical_date>/part-0.parquet`, one full copy per run date of the tables Gold needs. Private columns (`notes`, preference content, `evidence`, `explanation`, resume paths) are excluded. The export uses the `engine_reader` login, which cannot read them.

## Gold contract

Built by dbt on DuckDB, then written to `data/gold/<model>/`. Power BI and Excel read the Parquet and exported files rather than the DuckDB file, which only one process can open for writing.

| Model | Grain | Answers |
|---|---|---|
| dim_date, dim_company, dim_skill, dim_role_category | One row per member | Shared dimensions |
| dim_job | One row per canonical job | Current job attributes |
| fct_listing_change | One row per snapshot | New, changed, closed and reopened adverts over time |
| fct_job_skill | One row per job and skill | Skill demand |
| fct_job_evaluation | One row per job, latest evaluation | Fit distribution, common gaps |
| fct_application | One row per application, with a date per stage | Conversion, time in stage |
| fct_pipeline_task | One row per task attempt | Duration, throughput, retries |
| mart_job_market_weekly | Week, category, workplace type | Volume, freshness, salary range and share of jobs stating pay |
| mart_skill_demand_monthly | Month, category, skill | Share of jobs asking for a skill |
| mart_application_funnel | Month | Counts and rates per stage |

Rules for readers:

- Medians, not averages, for salary. Different currencies are never combined, and the share of jobs with stated pay is always shown.
- Rates carry their denominator. Below 20 applications the report shows counts only.
- Trends count only sources active for the whole period; otherwise adding a board looks like market growth.

## Quality checks

| Check | Layer | Severity |
|---|---|---|
| Bronze row count equals `records_fetched`, and the file hash matches | bronze | error |
| No Bronze file without a batch, and no batch without its file | bronze | error |
| More than 20% of a batch rejected | silver | error |
| Complete fetch returns no jobs where the last one had some | silver | error |
| External id unique within a batch | silver | error |
| Every open canonical job has an open advert | silver | error |
| Every enabled source checked in the last 48 hours | silver | warn |
| Company, location or salary null rate rises sharply against the last 7 runs | silver | warn |
| Keys, relationships and accepted values (dbt tests) | gold | error |
| Gold job count equals PostgreSQL job count | gold | error |

Thresholds are starting points, to be tuned once real runs exist.
