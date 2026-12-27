# Engineering performance and decision log

A dated record of what was decided, what was measured, and what changed as a result. Entries are added, never rewritten. Values live in [metric_measurements.csv](metrics/metric_measurements.csv), definitions in [metrics_catalog.csv](metrics/metrics_catalog.csv).

## Rules

- Every entry names its dataset size, whether the data is synthetic or real, and the environment.
- Results are compared only at the same dataset size and environment.
- A measurement is repeated before it is used to claim an improvement. If repeats disagree, the range is reported.
- A metric marked `not_instrumented` in the catalog has no measurements, because the infrastructure it needs does not exist.
- `pipeline_metrics` in PostgreSQL holds automatic measurements from every run. The CSV holds deliberate benchmarks.

## Environments

| Name | Description |
|---|---|
| laptop-embedded-pg16 | AMD Ryzen 7 5825U, 8 cores, 13.8 GB RAM, SSD, Windows 11. PostgreSQL 16.15 embedded build with default settings. Used because Docker did not start; Docker results will be a separate environment |
| laptop-docker-pg16 | Same laptop. PostgreSQL 16.15, Debian image, in Docker Desktop 4.91.0 on WSL 2: default server settings, 1 GB memory limit, port published to Windows. Containers of other projects were running but idle |
| laptop-docker-throwaway | Same Docker, but a new container per run, without a published port and measured from inside |

## Decisions

| ADR | Decision | Evidence so far |
|---|---|---|
| [001](decisions/ADR-001-system-of-record.md) | PostgreSQL as system of record | Constraint tests |
| [002](decisions/ADR-002-historical-storage.md) | Raw history in Parquet | Payload sizes |
| [003](decisions/ADR-003-ingestion-strategy.md) | Documented job APIs, fetched conditionally | Live responses |
| [004](decisions/ADR-004-identity-and-deduplication.md) | Rules for certain matches, review for the rest | Id reuse on three boards |
| [005](decisions/ADR-005-snapshot-history.md) | Append-only snapshots on change | Benchmark E-004 |
| [006](decisions/ADR-006-application-lifecycle.md) | Event log enforced by trigger | Constraint tests |
| [007](decisions/ADR-007-deterministic-scoring.md) | Deterministic scores with coverage | Worked example only |
| [008](decisions/ADR-008-analytics-engine.md) | dbt on DuckDB over Parquet | None yet |
| [009](decisions/ADR-009-orchestration.md) | Prefect with our own run ledger | None yet |
| [010](decisions/ADR-010-data-access-and-migrations.md) | psycopg and Alembic | Dependency resolution, then E-010 |
| [011](decisions/ADR-011-bronze-postgres-consistency.md) | File first, then a state change; files identify themselves | State tests. Recovery itself is Phase 3 |
| [012](decisions/ADR-012-source-permission.md) | A permission assessment per source, enforced by the database | Constraint tests |
| [013](decisions/ADR-013-versioned-evaluation-inputs.md) | Separate versions for profile, preferences and scoring | Constraint tests, E-008 |
| [014](decisions/ADR-014-local-infrastructure.md) | One pinned container, four logins | Privilege tests, E-007, E-011 |

## Log

### E-001 · 2026-12-26 · Live responses differ from the documentation
**Checked:** one request each to Greenhouse, Lever and Ashby.
**Found:** Greenhouse returns `first_published` in its list, Lever returns `createdAt`, and Ashby returns `id`. The documentation pages do not list them there. All three send an ETag.
**Result:** posting dates are available from all three, but mean different things, so `posted_at_basis` was added. Adapters must tolerate these fields disappearing.

### E-002 · 2026-12-26 · Requisition ids do not identify a job
**Checked:** 988 posts on three public Greenhouse boards.
**Found:** on the largest board, 200 of 719 posts share a requisition id with another post, and 37 of 71 such groups contain different titles.
**Result:** a requisition id became one signal among several (ADR-004).

### E-003 · 2026-12-26 · The approved stack installs together
**Checked:** a dry-run resolution of all runtime and development packages on Python 3.12.
**Found:** 151 packages, no conflicts. dbt-core resolves to 1.12.0 rather than the newest 1.12.8, and rapidfuzz to 3.14.7 rather than 4.0.1.
**Result:** Python 3.12 is proposed. This was a resolution only; nothing has been run on this set yet.

### E-004 · 2026-12-26 · Index benchmark on the proposed schema
**Workload:** 100,000 synthetic jobs and adverts, 300,000 snapshots, 300,000 evaluations. Median of 7 runs with a warm cache, in two attempts. Attempt 2 is the script as committed. It loads faster than attempt 1 by using shorter descriptions (128 instead of 512 characters) and `synchronous_commit = off`, so the attempts are similar but not identical.

| Query | Index | Without | With | Size | Decision |
|---|---|---|---|---|---|
| Top 50 ranked open jobs | ix_evaluations_ranking | 130–136 ms | 1.6–1.7 ms | 12 MB | Keep |
| Dedup candidates for one title | ix_job_listings_company_title | 10.5–10.8 ms | 0.03 ms | 5 MB | Keep |
| All adverts of 50 jobs | ix_source_listings_job | 11.4–12.4 ms | 0.04–0.05 ms | 2 MB | Keep |
| Latest snapshot per advert, one board | on (source_listing_id, observed_at) | 5.0–5.2 ms | 2.4–3.6 ms | 9–12 MB | **Removed** |
| Open adverts of one board | partial, on open adverts | 0.5–0.8 ms | 0.3–0.4 ms | 0.5 MB | **Not added** |

**Reasoning:** the first three turn full scans into lookups. The last two save at most 3 ms per board per day, because existing unique indexes already start with the right column. The snapshot index also slowed inserting 20,000 rows, by 8% in the first attempt and 47% in the second. Both attempts point the same way, but the setups differed and the sizes disagree, so no exact figure is claimed.

**Limits:** the data is uniform and fully cached, and descriptions are short. Real data will be uneven. The remaining indexes serve small tables and were not measured. Repeat in Docker in Phase 2 and at 10,000 and 1,000,000 jobs in Phase 7.

**To reproduce:** `python -m tests.performance.index_spike 100000` with `DATABASE_URL` set.

### E-005 · 2026-12-26 · Docker failed because of who started it, not because of its files
**Symptom:** Docker Desktop stopped at startup because it could not rename `run\sailor-ingest.sock`: "The file cannot be accessed by the system".
**First explanation, wrong:** socket files damaged by the power loss of 21 December. That suggested renaming the `run` folder, which I had recommended.
**Checked:** a leftover socket made for the test could be renamed normally. Three renamed copies of the folder already existed from earlier attempts, and those of 31 October have no crash near them. The same four files were then read from two places: every one failed with error 1920 from a shell inside the Claude desktop app, and every one was healthy from a normal terminal.
**Found:** the desktop app gives the programs it starts a separate view of `%LOCALAPPDATA%`. Docker had been started from inside it. After a reboot, Windows started Docker normally with the same folder, untouched.
**Result:** nothing was renamed or deleted. Docker must be started from Windows, never from an agent's shell; this is in the runbook and in `CLAUDE.md`. Diagnostics are kept locally in `logs/diagnostics/docker-startup-2026-12-26/`.

### E-006 · 2026-12-26 · Design review
**Decided:** the design was approved with eight decisions, listed in the [design review](design_review.md).
**Changed in the schema before it became migration 0001:** 27 tables became 30. `source_permission_assessments`, `preference_versions` and `scoring_config_versions` were added. Batches gained a global key, attempts, a `stored` state and a file hash.
**Checked:** nine of the new rules were broken one at a time in a copy; the tests caught all nine, and the unchanged copy passed.

### E-007 · 2026-12-26 · The Alpine image was four times slower at inserts
**Observed:** loading the 100,000-job dataset took 227 s in Docker with the Alpine image, against 51 s on the embedded server. Query plans and buffer counts were the same.
**Checked:** the same inserts with foreign keys in throwaway containers. Checksums and the memory limit made no difference. With PostgreSQL 16.15 in both images, 50,000 rows took 8.4 s on Alpine (8.3 to 9.1) and 2.1 s on Debian (2.0 to 2.2). A simple scan took the same time on both.
**Result:** the project uses the Debian image. The full load then took 57 s and 54 s. The volume, which held only the seed rows, was rebuilt.
**Not determined:** which part of the Alpine build is responsible. The C library is the main difference and the likely cause, but it was not isolated. Other workloads may differ less.
**To reproduce:** `python -m tests.performance.image_benchmark postgres:16.15-alpine postgres:16.15-trixie`

### E-008 · 2026-12-26 · Index benchmark repeated in Docker
**Workload:** as in E-004, two attempts, on the final schema. The ranking index now starts with four configuration columns instead of two.

| Query | Index | Without | With | Size | Decision |
|---|---|---|---|---|---|
| Top 50 ranked open jobs | ix_evaluations_ranking | 101–108 ms | 0.6–0.7 ms | 18 MB, was 12 | Keep |
| Dedup candidates for one title | ix_job_listings_company_title | 10.7–10.9 ms | 0.03 ms | 5 MB | Keep |
| All adverts of 50 jobs | ix_source_listings_job | 12.5–12.9 ms | 0.05 ms | 2 MB | Keep |
| Latest snapshot per advert, one board | on (source_listing_id, observed_at) | 5.1–5.8 ms | 2.9–4.0 ms | 9 MB | Not added |
| Open adverts of one board | partial, on open adverts | 0.7–0.8 ms | 0.4–0.5 ms | 0.5 MB | Not added |

**Result:** every decision of E-004 stands. The snapshot index slowed inserting 20,000 rows by 10% and 19%.
**No new index was added** for permission assessments: the table holds a few rows per board.

### E-009 · 2026-12-26 · Cost of talking to the database
Medians of two attempts: opening a connection 23–24 ms, a round trip 1.8 ms, a durable single-row commit 3.1 ms, both migrations on an empty database 0.7 s.
**Consequence for Phase 3:** at 1.8 ms each, a million separate statements would spend 30 minutes on round trips alone. Loading must send rows in bulk (`COPY` or multi-row inserts) and reuse one connection per stage.

### E-010 · 2026-12-26 · Dependencies exercised, not only resolved
**Checked:** every approved library on its intended job, in the locked versions: psycopg, Alembic and SQLAlchemy through the migrations; pydantic-settings, PyYAML and Typer through settings, configuration and command line; httpx against a local server (ETag, 304, 429, timeout); PyArrow and DuckDB on a Bronze-like file; openpyxl with formula-like text; RapidFuzz on titles; dbt building, testing and publishing Parquet, and failing on bad data; Prefect retrying a task and reporting a failed flow.
**Found:** all work together on Python 3.12 and Windows. The lock file has 158 packages, seven more than the first resolution, because development tools were added.
**Watch:** Prefect and dbt include usage telemetry, which must be switched off when they run for real in Phase 6. One small dbt build or Prefect flow takes 15 to 50 s here including startup while other tests run, so tests of them stay few.

### E-011 · 2026-12-26 · Data survives interruption
| Interruption | Time until a query succeeds | Data |
|---|---|---|
| `docker compose restart` | 2.4 s | Intact |
| `docker compose down`, then `up` | 4.3 s | Intact, in a new container |
| `kill -9` with an open transaction, then `up` | 4.9 s | Committed rows intact, uncommitted row gone |

One run of `tools/verify_persistence.py`; an earlier run on the Alpine image gave the same outcome. The database was small, so recovery after a crash during a large load will take longer.
**Not checked:** a restart of Docker Desktop or of the computer, a full disk, and loss of the disk. There is no backup yet.
