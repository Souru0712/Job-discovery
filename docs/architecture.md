# Architecture

Status: approved 2026-12-26. Built: configuration, logging, database access, schema, Bronze, recovery and CSV import. The other components are designs; [pipeline contracts](pipeline_documentation.md) lists the state of each stage. Reasons and alternatives are in the [decision records](decisions/).

## System overview

```mermaid
flowchart LR
    subgraph sources["Permitted sources"]
        ATS["Greenhouse, Lever, Ashby<br/>documented public APIs"]
        MAN["CSV file of jobs<br/>entered by the user"]
    end
    subgraph engine["Python application"]
        ING["Ingestion"]
        PROC["Normalize, deduplicate,<br/>track history"]
        EVAL["Evaluate"]
        CLI["Command line<br/>reviews and applications"]
    end
    subgraph storage["Storage"]
        BR[("Bronze<br/>Parquet")]
        PG[("PostgreSQL<br/>system of record")]
        SV[("Silver exports<br/>Parquet")]
        GD[("Gold<br/>Parquet")]
    end
    CFG["YAML configuration"] --> ING & PROC & EVAL
    ATS --> ING
    MAN --> ING
    ING --> BR --> PROC --> PG
    PG <--> EVAL
    USER(["User"]) --> CLI <--> PG
    PG --> SV --> DBT["dbt on DuckDB"] --> GD
    GD --> OUT["Excel, CSV, Power BI"]
    PREFECT["Prefect schedule"] -.-> ING
```

Prefect calls the application. The application never imports Prefect outside `orchestration/`, so every stage also runs from the command line or a test.

## Who owns which data

| Store | Holds | Rebuilt from | If lost |
|---|---|---|---|
| Bronze Parquet | Raw records, never modified | Nothing. Sources only serve the present | History is gone; back it up |
| PostgreSQL, job tables | Canonical jobs, adverts, snapshots, evaluations | Bronze and configuration | Replay |
| PostgreSQL, application tables | Applications, events, resume metadata, merge decisions | Nothing. Entered by hand | Restore from backup |
| Silver exports, Gold | Copies for analysis | PostgreSQL | Re-export |

Data moves in one direction. Nothing reads Gold or Excel back into PostgreSQL, so there is never a question about which copy is right.

## Components

| Package under `src/automation_engine/` | Responsibility | Must not |
|---|---|---|
| `core` | Settings, YAML configuration, logging, errors | Import any other package |
| `ingestion` | One collector per source type | Interpret or clean data |
| `processing` | Pure functions: normalize, match, extract skills, score | Perform I/O |
| `storage` | SQL, Bronze reader and writer, Silver export | Contain business rules |
| `workflows/job_search` | Combine the above into stages and runs; recovery | Import Prefect |
| `cli` | The `engine` command | Contain business rules |
| `monitoring` | Run ledger, metrics, quality checks | Change business data |

Keeping `processing` free of I/O is what makes scoring and matching testable without a database.

A collector returns a `Payload`: raw records, the hash of the response and whether it is complete. `collect_csv` is the only one so far. Adding a source means one collector, one normalizer and one entry in `ingestion/source_types.py`. A type without a collector can be registered and assessed, but not enabled.

## History

Three levels, each with a different question:

| Question | Where | Written |
|---|---|---|
| What exactly did the source send? | Bronze Parquet | Every fetch whose content changed |
| When did this advert change, close or reopen? | `job_listing_snapshots` | Only on change |
| What is true now? | `job_listings`, `source_listings` | Updated in place |

How a fetch becomes history:

1. The request sends the previous `ETag`. On HTTP 304, or when the payload hash matches the last one, the batch is `not_modified`: open adverts get a new `last_seen_at` and nothing else is written.
2. Each record is normalized and hashed over its business fields. Greenhouse `updated_at` is left out of the hash because it is a bookkeeping field.
3. A new hash writes a snapshot. An unchanged hash only updates `last_seen_at`.
4. An advert missing from a **complete** fetch adds one to `consecutive_misses`. At the threshold (default 2) it is closed. Failed fetches never count, and a board that suddenly returns no jobs raises a quality error instead of closing everything.
5. The canonical job closes when all its adverts are closed.

Replaying Bronze after a parser fix increases `normalizer_version` and adds `reprocessed` rows. Earlier rows remain, so the effect of a parser change can be measured. Batches are replayed in chronological order.

## Lineage

Every canonical value can be traced to the raw record:

```mermaid
flowchart LR
    E["job_evaluations"] -->|snapshot_id| S["job_listing_snapshots"]
    J["job_listings"] -->|primary_snapshot_id| S
    S -->|source_listing_id| L["source_listings"]
    S -->|batch_id| B["ingestion_batches"]
    S -->|bronze_record_id| P[("Bronze record")]
    B -->|bronze_path| P
    B -->|run_id| R["pipeline_runs<br/>code_version"]
    E -->|profile_version_id| V["profile_versions"]
    E -->|preference_version_id| PV["preference_versions"]
    E -->|scoring_config_version_id| SC["scoring_config_versions"]
    B -->|assessment_id| PA["source_permission_assessments"]
```

## Deduplication

| Step | Rule | Result |
|---|---|---|
| 1 | Same source and external id | Same advert, updated |
| 2 | Link resolves to an advert already known, for example a CSV row pointing at a Greenhouse URL | Merged automatically |
| 3 | Different source, same company, requisition id, normalized title and location | Merged automatically |
| 4 | Different source, same company, similar title, location and description | Candidate for review |
| 5 | Anything else | New job |

Adverts within one source are never merged with each other. A requisition id is not enough on its own: on one public board measured on 2026-12-26, 200 of 719 posts shared a requisition id with another post, and 37 of those 71 groups contained different titles. See [ADR-004](decisions/ADR-004-identity-and-deduplication.md).

When sources disagree, each attribute comes from the source with the lowest `precedence` that has a value. A merge is refused if both jobs already have applications; the user decides.

## Failure handling

| Failure | Behaviour |
|---|---|
| Timeout, HTTP 429 or 5xx | Three retries with growing delay, honouring `Retry-After`, then the source fails and others continue |
| HTTP 404 on a board | No retry. The source fails and is reported; its jobs stay open |
| Malformed record | Quarantined; batch continues. Not built yet: more than 20% rejected fails the batch |
| Crash between Parquet and PostgreSQL | Every step leaves a recognizable state with one recovery; see [ADR-011](decisions/ADR-011-bronze-postgres-consistency.md) |
| Crash while loading PostgreSQL | One transaction per batch; the batch stays `stored` and is loaded again from Bronze |
| Two runs at the same time | The second waits 5 seconds for the lock, then stops |
| A batch cannot be loaded | Later batches of that source wait, other sources continue |
| Permission approval lapses | The next batch is refused by the database; other sources continue |
| Computer off at the scheduled time | The next start runs one catch-up. Days in between cannot be recovered, since sources only serve current data |

## Security

- PostgreSQL listens on `127.0.0.1` only. Migrations, pipeline and reports use separate logins. The pipeline's cannot alter the schema or delete history, and the reporting one cannot see private columns ([ADR-014](decisions/ADR-014-local-infrastructure.md)).
- Secrets come from `.env`, generated with random values. The real profile and preferences, resumes and data folders are ignored by Git, and only sample files are committed.
- Job descriptions are untrusted. HTML is reduced to text, and spreadsheet cells starting with `=`, `+`, `-` or `@` are written as text so they cannot run as formulas.
- URLs entered by the user are stored, not fetched.
- Logs carry ids, counts and error classes, never payloads, notes, salary targets or file paths of resumes. Private field names are masked, and PostgreSQL errors are reduced to code, table and constraint, because their full text quotes the failing row.

## Capacity

Measured on 2026-12-26 from one response per source: about 13 KB of JSON per job on Greenhouse (23 jobs, 309 KB) and 47 KB on Ashby (57 jobs, 2.7 MB). At 50 boards of 100 jobs, a full fetch is roughly 65–235 MB before compression. ETags and Parquet compression will reduce what is stored; the actual ratio is measured in Phase 3.

PostgreSQL tables are not partitioned in v1. At the proposed scale the largest table stays in the low millions of rows, where partitioning adds maintenance without a measured benefit.

## Project structure

Differences from the tree in the brief:

| Change | Reason |
|---|---|
| Root is this folder, not a nested `personal-automation-engine/` | The repository is already dedicated to the project |
| `browser/` and `analytics/` packages omitted | Nothing uses a browser in v1, and analytics lives in `dbt/` |
| Migrations are SQL files in `migrations/sql/`, called by short Alembic scripts | The SQL stays readable and is the source of the generated documents |
| `tools/` added | Generates the data dictionary and ERD from the schema, so they cannot drift |
| `data/private/` added | Resumes and the real profile, ignored by Git |
| Other folders created when first used | Avoids empty placeholders |
