# Engineering design review

Approved on 2026-12-26. Reasoning and alternatives are in the linked records.

## Main choices

| Topic | Choice | What it costs |
|---|---|---|
| [System of record](decisions/ADR-001-system-of-record.md) | PostgreSQL | A server, for a volume SQLite could handle; chosen for integrity and learning |
| [Raw history](decisions/ADR-002-historical-storage.md) | One Parquet file per batch, pointer in PostgreSQL | Two stores to keep consistent |
| [Sources](decisions/ADR-003-ingestion-strategy.md) | Greenhouse, Lever, Ashby, CSV | Covers only companies you list |
| [Deduplication](decisions/ADR-004-identity-and-deduplication.md) | Merge only certain matches, review the rest | Some duplicates and a review queue |
| [History](decisions/ADR-005-snapshot-history.md) | Append on change, edits blocked | Window functions for past states |
| [Applications](decisions/ADR-006-application-lifecycle.md) | Events enforced by a trigger | Some logic lives in the database |
| [Scoring](decisions/ADR-007-deterministic-scoring.md) | Weighted rules with coverage | A skill list to maintain; default weights are guesses |
| [Analytics](decisions/ADR-008-analytics-engine.md) | dbt on DuckDB over dated exports | Data up to a day old |
| [Orchestration](decisions/ADR-009-orchestration.md) | Prefect outside the application | Runs only while the computer is on |
| [Data access](decisions/ADR-010-data-access-and-migrations.md) | Plain SQL and Alembic | More SQL by hand |

## Outcome, 2026-12-26

Approved, with these decisions:

| # | Decision | Implemented by |
|---|---|---|
| 1 | Applications start at `saved`. Discovered and Evaluated belong to job evaluation | [ADR-006](decisions/ADR-006-application-lifecycle.md), unchanged |
| 2 | Evaluations keep references to snapshot, profile, preferences and scoring configuration, and are never overwritten | [ADR-013](decisions/ADR-013-versioned-evaluation-inputs.md) |
| 3 | Failure and recovery between Parquet and PostgreSQL are documented; batches are retryable and identifiable | [ADR-011](decisions/ADR-011-bronze-postgres-consistency.md) |
| 4 | Every source needs its own permission assessment before it is enabled | [ADR-012](decisions/ADR-012-source-permission.md) |
| 5 | All weights and preferences are configurable | `config/*.yaml`, ADR-013 |
| 6 | Dependencies are validated by running them | `tests/integration/test_dependencies.py` |
| 7 | The Docker failure is investigated before any change to its folder | Entry E-005 in the [decision log](engineering_performance_and_decision_log.md) |
| 8 | Setup, tests, shutdown and restart are reproducible | [Runbook](runbook.md) |

## Decisions still needed

Before Phase 3:

1. **Companies.** Which boards to collect, and an assessment of each one's terms, made by you.
2. **Fuzzy matches.** Always reviewed in v1, never merged automatically. Recommended: accept.

Before Phase 4 and later:

3. **Profile and preferences.** Your own `profile.yaml` and `preferences.yaml`. Until then only labelled sample data is used.
4. **Backups.** Where a daily copy goes. A second disk or cloud folder is needed, since a copy on the same disk does not survive a disk failure.
5. **Schedule.** Time of the daily run.
6. **More sources.** USAJOBS has the clearest permission but needs you to register. Email alerts need access to a mailbox. Neither is in v1 unless you ask.

## Assumptions

- One user, one computer, about 50 company boards.
- Adverts in English. Salaries are compared only within the same currency.
- A daily run is fresh enough.
- Two missed complete fetches mean an advert is closed.

## Weakest points

- **Default numbers.** Scoring weights, the 0.80 match threshold and the closure rule are judgements. The design makes them configurable and says how to calibrate them.
- **Parsing.** Greenhouse salary and workplace type come from text, and accuracy is unknown until measured.
- **Permission.** The job APIs are public and documented, but none explicitly addresses personal aggregation.
- **Benchmarks.** Measured on synthetic, uniform data. Real data will be uneven.
