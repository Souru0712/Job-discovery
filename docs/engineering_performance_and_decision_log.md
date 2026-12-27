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
| laptop-windows | Same laptop, Python on Windows, no database involved |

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
| [011](decisions/ADR-011-bronze-postgres-consistency.md) | File first, then a state change; files identify themselves | State tests, E-012, E-015 |
| [012](decisions/ADR-012-source-permission.md) | A permission assessment per source, enforced by the database | Constraint tests |
| [013](decisions/ADR-013-versioned-evaluation-inputs.md) | Separate versions for profile, preferences and scoring | Constraint tests, E-008 |
| [014](decisions/ADR-014-local-infrastructure.md) | One pinned container, four logins | Privilege tests, E-007, E-011 |
| [015](decisions/ADR-015-csv-import-and-bulk-load.md) | Strict CSV import, loaded as one set | Property tests, E-013 |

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

### E-012 · 2026-12-27 · Interrupted imports lose and duplicate nothing
**Question:** can an interruption at any point lose data, duplicate it, or report success wrongly?
**Method:** the tests number every SQL statement, commit and file operation of a run, and interrupt a fresh run at each number. The start is an empty database, a second import, or a restored older database with files it does not know, once complete and once still named `.tmp`. Afterwards recovery runs and the result is compared with an uninterrupted run: adverts, history, locations, rejects and row counts. If the response was in Bronze already, the source file is hidden first. Recovery then runs twice more, and the import once more; neither may change anything.

| Interruption | Cases | Completed from Bronze | Imported again, nothing was stored yet | Finished by itself |
|---|---|---|---|---|
| Process killed | 218 | 188 | 30 | |
| Connection lost before a statement | 192 | 168 | 24 | |
| Connection lost after it, so the outcome is unknown | 192 | 168 | 24 | |
| File operation fails, once or from then on | 52 | 32 | 10 | 10 |
| Power lost with half of the file written | 1 | | 1 | |

**Result:** 655 of 655 ended with the data of an uninterrupted run. So did 20 imports of 3,000 records killed at moments chosen by the clock, which checks that the numbering misses nothing. Killing PostgreSQL itself during a load is in E-015.
**Do the tests notice mistakes?** 25 safety rules were broken one at a time in a copy; the tests caught all 25, and the unchanged copy passed.

**Problems this work found, all fixed**
- A killed import kept its lock for as long as PostgreSQL worked on its last statement: 7 to 20 s in a test with a long one. PostgreSQL now checks for a lost client every second. The lock is free after 0.8 s, and the next run waits up to 5 s for it.
- A copied or restored database lacks the rights that belong to the database itself. `db bootstrap` grants them again, and `db check` reports their absence.
- The mutation check first counted a failure of the test itself as a success. In a copy without Git, one extra file was read, so faults hit the step before the intended one. Every case now proves which step it hit, and the unchanged copy must pass.

**Limits:** power loss is imitated by cutting the file in half. Two processes on different computers, and a disk that returns wrong data, were not tested.
**To reproduce:** `python -m pytest tests/failure_injection --every-step` (3 min 51 s) and `python -m tools.check_mutants` (1 min 56 s)

### E-013 · 2026-12-27 · What safety and loading cost
**Dataset:** synthetic CSV adverts of about 2.4 KB each, with words drawn at random. Ranges are the medians of two attempts.

| Step | 1,000 records | 10,000 records | 100,000 records, one attempt |
|---|---|---|---|
| Write the Bronze file | 0.04–0.05 s | 0.35–0.40 s | 4.1 s |
| of that, SHA-256 of the file | 0.001 s | 0.007 s | 0.07 s |
| of that, flush to disk | 0.001–0.002 s | 0.008 s | 0.01 s |
| Read it and check the hash | 0.02 s | 0.27–0.28 s | 2.4 s |
| Load, all adverts new | 0.28–0.31 s | 3.4–4.0 s | Not measured |
| Load, 10% changed | 0.14–0.15 s | 1.4–1.7 s | Not measured |
| Load row by row, all new | 6.4–6.5 s | Not measured | Not measured |
| Whole import, all new | 0.7 s | 5.1–5.5 s | Not measured |
| Import of an unchanged file | 0.07 s | 0.37–0.38 s | Not measured |

| Compression, 10,000 records | Write | Bytes per record |
|---|---|---|
| zstd | 0.35–0.40 s | 1,253 |
| snappy | 0.36–0.37 s | 2,442 |
| none | 0.29 s | 2,700 |

**Decisions**
- Hashing and flushing stay: together they are about 4% of a write at 10,000 records, and recovery depends on both.
- zstd stays: half the size of snappy. It costs 0.06 to 0.10 s per 10,000 records against no compression.
- Loading as a set stays: about 20 times faster than row by row at 1,000 records. The comparison is with the plainest loop, six statements per record. Sending rows in groups would lie in between and was not measured.

**Trade-offs and limits**
- A batch is held in memory. Measured peak of the Python process: 115–116 MB for 1,000 records and 318 MB for 10,000, with 78 MB before the import. Larger imports were not measured; see the estimate below.
- From 1,000 to 10,000 records the load takes 12 to 14 times as long. A single run at 20,000 took twice as long as at 10,000 (5.8 against 2.9 s), so it grows linearly there and no query plan breaks down.
- Recovery before each import takes 0.03–0.04 s with 1,000 Bronze files and 0.22–0.24 s with 10,000. ADR-002 names 10,000 files as the point to merge them; this is not a reason to do it earlier.
- The first version of this benchmark compared writes with and without the flush. The difference disappeared in the variation between runs, once with the wrong sign, so the flush is now timed by itself.
- Attempts that overlapped with another benchmark, or that ran into a time limit, were discarded and repeated.

**Estimate, not a measurement: memory for 100,000 records in one file.** About 2.3 to 2.5 GB. The lower figure continues the line between the two measured sizes (22 KB per additional record), the upper one uses the average at 10,000 (24 KB per record). It holds only if all of these do:

| Assumption | Why it may be wrong |
|---|---|
| Memory keeps growing in a straight line | Only two sizes were measured, and the estimate lies ten times beyond the larger one |
| Adverts have about 2.4 KB of text, like the synthetic ones | Real ones had 13–47 KB in Phase 1 (ADR-002), so they need more memory. How much more was not measured |
| All records are new and in one file | This is how it was measured. Several smaller files need less at a time |
| Enough memory is free | The measure is the largest working set in Windows, which leaves out memory that was moved to disk |
| Only Python counts | PostgreSQL comes on top, limited to 1 GB by its container |

It is not a supported size. Whoever needs one should measure it first, with adverts of realistic length.

**To reproduce:** `python -m tests.performance.ingestion_benchmark bronze` (or `load 10000`, `recovery`, `import 10000`)

### E-014 · 2026-12-27 · Startup time, and what the new tests cost
**Startup:** `engine config check` takes 1.29 s with the Phase 2 code and 1.32 s with the Phase 3 code, 9 alternating runs each, with overlapping ranges. No regression was found, although PyArrow is now loaded.
**Warning about older numbers:** the same Phase 2 code took 2.65 s one day earlier, before a restart of the computer. Times from different days are therefore not comparable; versions must be measured side by side.
**Regression:** all checks now take 75 to 87 s (four runs) instead of 62 s (one run), with 309 tests instead of 179. Running every failure case would take about 4 minutes, so the routine run uses one interruption per distinct state in the two most varied scenarios (130 cases). The complete run is for changes to ingestion or recovery.

### E-015 · 2026-12-27 · Server killed during a load, and an unclean shutdown of the computer
| Interruption | Time until a query succeeds | Data |
|---|---|---|
| `docker compose restart` | 1.4 s | Intact |
| `docker compose down`, then `up` | 3.1 s | Intact |
| `kill -9` with an open transaction | 2.6 s | Committed rows intact, uncommitted row gone |
| `kill -9` while loading 50,000 records | 3.0 s | No trace of the load. Recovery completed it from Bronze in 10 s, without the source file |

After both kills, the server log says that automatic recovery ran.

**Unplanned:** on 2026-12-26, probably around 21:39 when the server log ends, the computer went off without shutting down while the tests were running. Windows reported event 41 without an error code. It started again at 23:18. This answers two separate questions differently:

| Question | Observation | Conclusion |
|---|---|---|
| Does PostgreSQL recover its data after an unclean shutdown? | The project's database had the same revision and its 9 seed rows. `pg_amcheck` found no damage in it or in seven leftover test databases; three of these held loaded batches with consistent counts | Yes, in this one case. The project's database was idle and held no real data. The log lines of this particular recovery were not kept |
| Does the database become available again without help after a reboot? | Docker Desktop was not running for an hour, until a person started it at 00:20. The container then started by itself within 10 seconds | **No.** Docker's setting to start at sign-in is off, and Windows lists its startup entry as disabled |

**Correction to E-005:** it says that Windows started Docker after an earlier reboot. Whether the setting was on at that time is not known. It is off now, so nothing may rely on it.
**Not determined:** why the computer went off. The same event without a code occurred on 21 December. It fits a power loss or a freeze. The tests were putting load on the machine at that moment, so a connection cannot be excluded.
**Consequence:** two such events within a week make a backup (O1) more urgent. O2 stays open until an automatic start after a reboot has been observed.
