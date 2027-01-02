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
| [016](decisions/ADR-016-backup-and-restore.md) | Encrypted backups, proven by an isolated restore | E-016 to E-020, E-022 to E-026 |
| [017](decisions/ADR-017-backup-authenticity.md) | Signed backups. Design approved, not built | E-021, feasibility only |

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

### E-016 · 2026-12-27 · Can a dump be trusted? Test before designing the backup
**Question:** do the assumptions behind [ADR-016](decisions/ADR-016-backup-and-restore.md) hold? Nothing was built; this was a throwaway script with synthetic adverts of 2.4 KB in temporary databases. One run per size, so the times are only a first impression.

| | 10,000 jobs | 50,000 jobs |
|---|---|---|
| Database, Bronze | 52 MB, 12.5 MB | 219 MB, 62.5 MB |
| Count and hash the rows of all 31 tables | 0.2 s | 1.0 s |
| `pg_dump` with zstd | 0.9 s, 10.1 MB | 2.3 s, 49.9 MB |
| `pg_dump` with gzip | 1.4 s, 15.2 MB | 4.9 s, 75.4 MB |
| `pg_restore` into an empty database | 1.7 s | 5.0 s |
| `pg_basebackup` of the whole server, uncompressed | 1.1 s, 105 MB | 1.0 s, 271 MB |

**Confirmed:** the login `engine_owner` can dump and restore without superuser rights. Rows, content, schema and privileges were equal afterwards. A change made after the snapshot did not reach the dump. Two databases can swap names in one transaction; the test then rolled it back, so the commit is untested.

**Damaged dumps, 10,000 jobs, zstd**

| Damage | `pg_restore --list` | `pg_restore` | Content |
|---|---|---|---|
| Cut in half, or the last 1 KB missing | Accepted | Failed | |
| One byte changed at 20% or 80% | Accepted | Failed | |
| One byte changed at 50% | Accepted | **Succeeded** | **Different** |

**Consequence:** neither command proves that a backup is good. ADR-016 therefore keeps its own hash of every file and compares the restored content with the original.

**Copying Bronze:** 2,000 files with 300 MB took 20 s with a flush after each, a second run without new files 0.3 s, and reading all of them again 13 s. Source and copy were on the same disk.
**Not tested:** an external disk, a separate server, tables other than those an import fills, and interruptions.

### E-017 · 2026-12-27 · Assumptions of the backup design that were wrong
**Question:** do the parts work together the way the approved design says? Synthetic data, throwaway keys.

**Wrong, and changed**

| Assumption | What happened | Now |
|---|---|---|
| A separate network with one port on `127.0.0.1` isolates the drill | From the drill container, the main server answered at `host.docker.internal:5439` and at its container address, also with masquerading switched off. It still asked for a password | A network marked `internal` and no published port. All three tested addresses give no response, while the control from the main container succeeds. The program connects through `docker exec` |
| Any helper process may run in a PostgreSQL container | PostgreSQL is process 1 there and adopts orphaned processes. One that was killed looked like a crashed session: it ended all connections and recovered | `init: true` for the drill, and exactly one process per `docker exec` everywhere |
| `pyrage` reports a failed write | Version 1.4.0 reports success if the **last** write of an encryption fails, for example on a full disk. Then the end of the file is missing, up to 64 KB; a file of 5 KB is a single write, so all of it. Found by failing every write once | `core/encryption.py` keeps the error itself. The reading back after a backup would have found it too |
| A finished folder can be renamed at once | Windows refused it once with "access denied", probably because a virus scanner still had a new file open (not proven) | Four more attempts within 4.4 s |

**The main server** has the same weakness, since `compose.yaml` has no `init: true`. It did not crash: its log shows no recovery during all tests of this entry and of E-018. The backup starts only single processes there. Adding `init: true` is a recommendation; it needs a restart of the main container and was not done.

**Confirmed**

| Check | Result |
|---|---|
| File of 1 GB with `pyrage` | Encrypted in 3.0 s, decrypted in 2.4 and 2.5 s, at most 21 MB of memory, 0.03% larger |
| Changed, cut, empty, or opened with another key | Always refused. The content before the damaged place has already been passed on, so nothing may be used before the end |
| Exchange with the official `age` 1.4.0 | Works in both directions. Its key program makes post-quantum keys by default, which `pyrage` 1.4.0 refuses |
| `pg_dump` into encryption, decryption into `pg_restore`, 10,000 jobs | 1.0 s and 2.8 s, same bytes, no file in between |
| `pg_dump` killed halfway | The encrypted file **opens without an error**. Only the exit code of the program shows that something is missing |
| Program on the host killed during a dump | `pg_dump` in the container ends by itself within 2 s |
| Connection to the drill through `docker exec` | 0.19 s to connect, 2.7 ms per round trip, 50 MB in 0.95 s |

One run each unless two values are given.
**Consequence:** every one of these came from trying, not from reading. The isolation now has tests that fail if it is weakened.
**Not tested:** other versions of Docker Desktop, and other systems than Windows.

### E-018 · 2026-12-27 · Interrupted backups never look complete
**Question:** can an interruption or damage lead to a backup that is trusted wrongly, change something that existed before, or leave readable data behind?
**Method:** as in E-012. Every SQL statement, commit, file operation, started program and write into a stream is numbered, and a fresh run is interrupted at each number. The start is a system with one earlier backup and one import that is not backed up yet, all synthetic. Restores go into the drill environment. After each case the folder is checked with a key, all earlier files must be unchanged, no file may be readable, and the command is repeated.

| Interruption | Create | Copy | Check | Restore |
|---|---|---|---|---|
| Process killed | 97 | 61 | 12 | 114 |
| Power lost with half of a file written | 7 | 9 | 1 | |
| Connection lost before a statement | 44 | | | 74 |
| Connection lost after it | 44 | | | 74 |
| File operation or write fails once | 47 | 61 | 12 | 39 |
| From then on, every file operation fails | 39 | 61 | 12 | 17 |
| `pg_dump`, `pg_restore`, `git` or `docker` killed | 6 | | | 1 |
| **Total: 832** | **284** | **192** | **37** | **319** |

**Result:** all 832 kept every rule, and repeating the command succeeded each time. The 655 cases of imports and recovery (E-012) were repeated and still pass. A drill killed while its environment was running was cleaned up by the next one, which then passed; a foreign Docker volume and network with a similar name stayed.
**Do the tests notice mistakes?** 62 safety rules were broken one at a time, 37 of them new. The final run caught all 62, and the three unchanged copies passed.

**Problems this work found**

| Found by | Problem | Fixed |
|---|---|---|
| Failing every write | `pyrage` hides an error in the last write (E-017) | Yes |
| Interrupting `copy` | An unfinished record stayed in the source folder until the next `create` | Every command now cleans up as soon as it holds the lock |
| Interrupting `create` | Windows refused to rename a finished folder | Repeated for up to 4.4 s. The retry was needed again later, in a run without any fault |
| Mutation check, first run | Three rules had no working test: finding a password that lies across two blocks, and reading a new backup and a new copy again. The code was right, the tests did not show it | Tests added |
| Mutation check, first run | The unchanged copy failed too, so no result about the restore counted. One "difference" changed nothing, because the sample had a single company | The test now requires that rows change |
| Reading the code against ADR-016 | The restore did not check the private configuration | It decrypts it in memory and compares the hash |
| Asking what the check would miss | The comparison before and after a drill did not see a crash of the main server, because its start time stays the same | It also compares when the statistics were reset. Tested by crashing the drill server |

**Limits**
- Power loss is imitated by cutting a file in half. A disk that confirms writes it did not make is only found by reading again later.
- The case "docker killed" ends the program on the host. The death of Docker Desktop itself was not tested.
- In the complete run, three groups of cases first failed because the retry of a rename added a step and moved the numbering, not because of a broken rule. The rename now counts as one step, and these groups were repeated.

**Regression:** the routine checks take 241 s (one run; 302 s before the restore part was reduced) instead of 75 to 87 s, with 454 tests instead of 309. Only one drill can run at a time, so its tests cannot run next to each other. The routine run interrupts each kind of restore step once; the complete sweep takes about 12 minutes and the mutation check 9.
**To reproduce:** `python -m pytest tests/failure_injection --every-step` and `python -m tools.check_mutants`
**Repeated before the commit:** the complete sweep in one piece, without a failure: the same 832 and 655 cases, in 21 minutes instead of 12. The routine checks took 327 s instead of 241 s. The code was the same, so times on this computer vary by up to 80%; the cause was not examined.

### E-019 · 2026-12-27 · What a backup and an isolated restore cost
**Dataset:** synthetic adverts of about 2.4 KB, this project's Git history, two throwaway keys. Backup folder on the same internal disk. Medians of three runs; the drill twice.

| | 1,000 jobs | 10,000 jobs | 50,000 jobs |
|---|---|---|---|
| Create a backup and read it again | 0.75 s | 1.3 s | 4.1 s |
| of that, imports have to wait | 0.07 s | 0.07 s | 0.07 s |
| Check all hashes, without a key | 0.005 s | 0.02 s | 0.09 s |
| Check with a key, decrypting everything | 0.014 s | 0.09 s | 0.41 s |
| Copy to a second folder and check | 0.05 s | 0.10 s | 0.36 s |
| Size without Bronze | 1.5 MB | 10.5 MB | 50.2 MB |
| Bronze, stored once for all backups | 1.3 MB | 12.5 MB | 62.6 MB |
| Isolated restore until everything is compared | 10.7–11.0 s | 11.7–11.9 s | 17.5 s |
| of that, `pg_restore` with creating logins | 1.0–1.1 s | 1.8 s | 5.6–5.7 s |

**Encryption against none, and compression** (`pg_dump` only, nothing written to disk, 50,000 jobs)

| | Time | Size |
|---|---|---|
| zstd | 2.06 s (2.02 to 2.22) | 49.9 MB |
| zstd, encrypted | 2.04 s (2.03 to 2.09) | 49.9 MB |
| gzip | 4.5 s | 75.4 MB |
| none | 2.9 s | 151.8 MB |

**Decisions**
- Encryption stays on always. Its cost is smaller than the variation between runs, because it works while `pg_dump` is still producing.
- zstd stays: against gzip, half the time and a third less space.
- The pipeline lock is held for the snapshot only. The approved design held it during the dump and the copying; it would have blocked imports for the whole backup.

**Regression and trade-off: many small files.** 1,000 new files of 12 KB take 12 to 13 s, 5,000 take 61 s. Reading each of them for the first time after writing takes another 7 ms, later reads 0.5 ms. The pattern fits a virus scan on first use; that was not proven. With 50 new files a day this is about one second. A first backup of a year of them (18,250 files) would take about 6 minutes. That is calculated from these numbers, not measured. No change was made.

**Memory:** 85 MB at every size, 79 MB of it before the backup starts. Nothing is loaded completely.

**Full drill:** with 10,000 jobs and all packages installed into an empty environment, 182 s, of which the installation took 168 s. pip could use its cache of earlier downloads, so an empty computer needs longer; Phase 2 measured 6 minutes. **The first attempt failed:** one package (`dbt-core-experimental-parser`) exists only as source, and the drill had allowed only ready-built ones, unlike the runbook. The drill now uses the command from the runbook.

**What this says about the targets:** nothing final. The recovery time of 30 minutes would also include a new computer, Windows, Docker, the image, the disk and the key, and a step that does not exist yet: making the restored database the current one. All times are for the internal disk; an external one was not available. The first two drills after writing the code took 26 and 34 s while other tests were running, so times depend strongly on what else the computer does.
**To reproduce:** `python -m tests.performance.backup_benchmark create` (or `dump`, `files`, `drill`)

### E-020 · 2026-12-27 · An init process prevents the crash, and costs nothing measurable
**Question:** can the crash of E-017 be repeated on purpose, and does `init: true` prevent it without side effects?
**Method:** only in the isolated drill project, with the same image as the main container and 50 MB of invented rows. Each case ran three times next to an open session. A crash counts only if the session is lost **and** the statistics are reset; both always agreed.

| What ends | Crashes without init | With init |
|---|---|---|
| Orphaned process, killed by a signal | 3 of 3 | 0 of 3 |
| Orphaned process, ends with code 2 | 3 of 3 | 0 of 3 |
| The shell of a pipeline is killed, its two children become orphans | 3 of 3 | 0 of 3 |
| Orphaned process, ends with code 1 | 0 of 3 | 0 of 3 |
| Orphaned process, ends normally | 0 of 3 | 0 of 3 |
| The only process of a `docker exec` is killed | 0 of 3 | 0 of 3 |
| `docker exec` is killed on the host while `pg_dump` runs | 0 of 3 | 0 of 3 |

An orphan is a process whose parent ended first. Process 1 of the container inherits it.

| Side effect | Without init | With init |
|---|---|---|
| Process 1 | `postgres` | `docker-init` |
| `docker stop` | Clean shutdown, code 0, 1.04 s | Clean shutdown, code 0, 0.99 s |
| `docker kill`, then start | Recovers by itself | Recovers by itself |

**Result:** cause and remedy are confirmed. New: a signal is not needed, exit code 2 is enough. The last two rows of the first table are how this project works with the main container, so it does not cause the crash itself. A pipeline typed by hand can.
**Decision:** the drill keeps `init: true`. For the main container it is recommended (O5) but **not changed**: it needs an approval, and a restart in which the container is created again and the data volume is kept.
**Limits:** Docker Desktop on this computer only. The stop times are one run each. The main container itself was not tested; it also has a published port, an automatic restart and limited logs, which the drill has not.
**To reproduce:** `python -m tests.performance.init_experiment` (about four minutes)

### E-021 · 2026-12-27 · Windows can sign a backup index
**Question:** is the signature proposed in [ADR-017](decisions/ADR-017-backup-authenticity.md) possible without a new package? Throwaway keys, an invented index with 1,000 entries, `ssh-keygen` of Windows (OpenSSH 9.5p2), throwaway script.

| Case | Result |
|---|---|
| Genuine | Accepted. Signing took 0.05 s, checking 0.04 s |
| One character of the index changed | Refused |
| Signed with another key | Refused |
| Signed for another purpose | Refused |
| Signature missing, or empty | Refused |
| Key with a passphrase, and nobody there to type it | Waits without end; stopped after 20 s |

**Consequence:** the approach works. A command that signs must refuse to start without a terminal, or it would hang.
**Not shown:** that backups are protected. Nothing of this is built, and O3 stays open.

### E-022 · 2026-12-27 · Rehearsal of the external disk exercise
**Question:** do the steps of the [exercise](external_disk_exercise.md) work as written, before the user carries them out with real keys?
**Method:** the synthetic system of `tools.backup_test`, 15,623 invented rows in 31 tables and 4 Bronze files. Throwaway keys. **No external disk:** a second folder on the internal disk took its place.

| Step | Result |
|---|---|
| Create the system from nothing | 14 s. Every table has rows |
| Each server gets the four passwords of the other one | All eight refused |
| Prepare a folder on `C:` as external | Refused, as it should be |
| Create, copy, verify with and without a key, check both keys | All pass |
| Restore with the working key, while the local backups were moved away | Equal to the original, 11.4 s |
| Restore with the recovery key, with all packages installed | Equal to the original, 342 s. **Not comparable** with the 182 s of E-019: test suites ran at the same time |
| Main server | Not restarted, and its tables have the same content as before |

**Found:** the drill reports a failure for a good backup if a batch was stored but not loaded when the backup was made. Everything equals the original, but `batch verify` of the restored code ends with an error, because a batch is waiting. Reproduced once in a temporary database. Not fixed; running `engine batch recover` before `backup create` avoids it.
**Not shown:** anything about an external disk or real keys. Disconnecting the disk, typing a key and opening a file with the `age` program were not rehearsed. O1 stays open.
**To reproduce:** the steps of the exercise with a second folder, prepared without `--kind external`

### E-023 · 2026-12-27 · The order of check results depended on the clock
**Found:** an existing unit test failed in 3 of 7 runs, although it had always passed before. It records "verified" and then "not verified", and expects the second to count.
**Cause:** a result is named after its time. The clock that Python 3.12 reads on Windows moves in steps: 2 ms in the median and up to 16 ms, measured for one second. Two results within one step got the same time, and a random part of the name decided which one counted as the newest. The same would happen after the clock was set back.
**Consequence:** `engine backup list` could have shown an older result, also "verified" after a failed check. It needs two results for the same backup within 16 ms, so it is unlikely outside of tests. No real backup exists.
**Fix:** a new result always gets a later time than the newest one that exists. Tested with a clock that stands still and one that goes back. The rule was added to the mutation check.
**Repeated after the fix:** all 832 cases of the backup and 655 of imports and recovery kept every rule, and all 63 broken rules were caught. The sweep ran in four parts side by side, so its times cannot be compared with E-018.
**Lesson:** a test that fails now and then can be right. Repeating it until it passes would have hidden this.

### E-024 · 2026-12-27 · The drill accepts a backup with unfinished imports
**Problem:** E-022 found that the drill failed for a good backup while a batch waited to be loaded. Reading the recovery code showed a second trigger: an import that ended after its file was complete, but before the database knew it. `batch verify` calls such a file "not in use by any batch".
**Reproduced first:** a new test with both kinds of unfinished import failed with exactly these two messages.
**Fix:** the restored code runs `batch recover` before `batch verify`, as the runbook asks for after a restore. The comparison with the original comes before both, so recovery cannot hide a difference. Only the restored copy is changed.
**After the fix:** the drill passes, one file is registered, two batches are loaded and all four are intact. The original stays as it was.
**Still a failure, on purpose:** an import that recovery cannot finish, for example because its source is not registered. Tried once by hand; the drill fails and names the reason. The original system has the same problem then, and a person must act.
**Cost:** one more start of the command line in every drill.

### E-025 · 2026-12-27 · A drill failed because a connection took more than 5 s
**Found:** one drill failed while checking E-024: `batch verify` of the restored code could not connect within 5 s. Three test suites were running side by side. The backup was good.
**Root cause: not proven. Likely explanation:** a busy computer. The drill publishes no port, so every connection first starts a process in the container, and that takes longer under load. The limit of 5 s was chosen for a direct connection.

| Time until the server answers through such a process | Connections | Median | Slowest |
|---|---|---|---|
| Only the drill part of the checks running | 68 | 0.26 s | 0.44 s |
| Routine checks and failure sweep at the same time | 772 | 0.36 to 0.74 s | 2.13 s |
| Failure sweeps and broken-rule check at the same time | 576 | 0.53 s | 3.89 s |

None of these took longer than 5 s, so the failure itself was not seen again. The measurement ends at the first answer of the server and leaves out the login.
**Mitigation:** connections to the drill may take 30 s, also those of the restored code. The limit of the application stays at 5 s. A new test delays a connection by 7 s: before the change it failed with the same message, now it passes. This shows that a slow connection leads to this failure, not what made the real one slow.
**After both changes (E-024, E-025):** all 466 tests pass, also with the other suites running next to them. All 832 cases of the backup and 655 of imports and recovery kept every rule, and all 63 broken rules were caught.
**Trade-off:** if the server of the drill does not answer at all, the drill says so later.
**Not measured:** a computer under even higher load. A drill that reports `connection timeout expired` says nothing about the backup and should be repeated.

**Added on 2026-12-29: potential contributing factors, not an explanation.** The run of all checks on the commit with this fix took 837 s on 2026-12-27, with nothing else of this project running. E-018 had 241 and 327 s, with 454 instead of 466 tests. Read right after the slow run:

| Observed | Value |
|---|---|
| Power | On battery at 38%, mode "High efficiency" |
| Free memory | 2.0 of 13.8 GB |
| Processor load | 28% |
| Time until the server answers, 34 connections | Median 0.26 s, slowest 0.30 s |

Each of the first three could slow the computer down, and a slow computer would fit the timeout. This does not make them the cause: power and memory were not recorded when the drill failed, the factors were seen only together, and connections were fast in the same state. **The root cause remains unproven.** Finding it needs runs in which one factor changes at a time; none were made. From now on, power source and mode are recorded with times, first in the external disk exercise.

**Also added on 2026-12-29: it happened again, without the extra process.** Three runs of all 466 tests on this day, with the same code, on battery and in the mode "High efficiency":

| Run | Total | Unit tests alone | Result |
|---|---|---|---|
| 1, in two parts side by side | 560 s | 25 s | All pass |
| 2, in two parts side by side | 718 s | 124 s | 21 tests not started, 2 failed |
| 3, in one piece, started when no tests of another project were running | 436 s | 19 s | All pass |

- **21 tests not started:** a *direct* connection to the main server took more than 5 s. Starting a process in the container is therefore not the whole explanation given above.
- **One failed:** a drill that the test kills on purpose had not got that far within the 90 s the test allows.
- **One failed:** the drill reported that a container had changed which is not its own. It can have been the container of the drill just before, whose `docker compose` may have gone on after the test gave up. The drill lists its own containers first and all containers second, so one that appears in between counts as foreign. This follows from the code and was not reproduced. It would be a false alarm, not a missed problem.

The unit tests use neither Docker nor PostgreSQL and took five times as long in run 2, so the whole computer was slow. **What slowed it is not known**, because load was not recorded in that run. Battery and power mode were the same in the runs that passed, so they are not enough on their own. In run 3 a direct connection was timed every 2 to 3 s: 201 connections, slowest 0.11 s, with the processor at up to 100%. A processor kept busy by these tests alone does not explain it either. No limit was changed because of this.

### E-026 · 2026-12-29 · The exercise must use the stored keys, not the files they came from
**Problem, found in the review of 2026-12-27:** the restore commands of the [exercise](external_disk_exercise.md) read the key files that an earlier step had just written. They would have passed with a wrong entry in the password manager or a mistake on paper, which is exactly what has to be found out.
**Change:** the key stick is unplugged once the keys are stored, and every later step asks for the key. Encryption of `C:` and the power mode are recorded first. No code changed, because the drill already asked for the key when no file is named.
**Tried** with throwaway keys and the synthetic system. The key files had been moved away, and a script typed the keys into a real PowerShell 5.1 window and read its screen:

| Case | Result |
|---|---|
| `keys check` with each key | Opens the backup. The key is not on the screen |
| Restore with the recovery key, on 2026-12-27 | Equal to the original, 28.6 s, on battery at 8% and in the mode "High efficiency". E-022 had 11.4 s, with unknown power settings and before `batch recover` was added to the drill (E-024). One run each, so this shows no cause |
| Manifest opened with `age` 1.4.0, key handed over by PowerShell | Opens. Only stars on the screen |
| The whole key file pasted instead of its one line | **The key was readable on the screen.** The first line answered the question, and PowerShell ran the others as commands. Its history file did not contain the key, but did contain a harmless line typed before |

**Result:** the instructions now say to store only the one line, and what to do if a key was shown.
**Not shown:** real keys, a password manager, paper, a stick, an external disk, the output of `manage-bde`, and `--full` with a typed key. This supports the corrected way of entering a key. It does not show that the user's own password manager, paper copy or external disk works. O1 stays open.

### E-027 · 2026-12-31 · A check before every push
**What happened:** the project was first uploaded to a public repository on GitHub, at the user's request. It holds no password, key or application data: all 296 objects of the history were searched for the eight current passwords and the usual forms of keys. It does hold documents about the protection of one computer that is still incomplete (O3, O4). They help somebody who already has access to it.
**Decided by the user:** a check before every push, results of the exercise outside of Git, and a rule in `CLAUDE.md`. The repository is meant to be private; only the user can change that on GitHub.
**Built:** `tools/check_push.py`, started by `.githooks/pre-push`. It stops a push to a repository that a visitor can see, or if that is unknown, and commits with a password, a key or an ignored file, also if it was deleted later.
**Tested:** 23 new tests, one of them with the real hook and a real `git push`. Ten rules were broken one at a time in a copy. At first two of them went unnoticed: one test accepted the wrong message, and one deleted the file in the newest commit, where it is still listed. Both tests were corrected, and then all ten were caught. On the real repository, which was public at that moment, the check stopped the push.
**Limits:** it does not recognize private text, only secrets and ignored files. It runs only in clones where it was switched on. The old versions of the documents stay in the history, so a public version later needs a repository with a fresh history.

### E-028 · 2027-01-01 · The repository stays public
**Decided by the user:** the repository on GitHub stays public. This replaces the intention in E-027 to make it private.
**Changed:** the check before a push accepts this one repository by name. It still searches every commit that is pushed there, and still refuses every other public or unknown repository. The rule in `CLAUDE.md` says that everything pushed is public.
**Accepted with it:** documents and older commits describe the protection of one computer that is still incomplete. They contain no password, key or application data, and the databases accept connections from this computer only. New findings of this kind go into `local/`.
**Tested:** five more tests: this repository is accepted and its commits are searched, and similar names are refused.
