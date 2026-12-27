# Progress ledger

## Status on 2026-12-27: local part of Phase 3 approved, backup and restore next

| Phase | State |
|---|---|
| 0–1 Design | Approved on 2026-12-26 with eight decisions |
| 2 Infrastructure | Approved on 2026-12-26, commit `cb9f6f6` |
| 3a Local ingestion | Approved on 2026-12-27 |
| Backup and restore (O1) | Architecture to be reviewed before anything is built |
| 3b External sources | Not started. Needs a review of design and permissions first |
| 4 and later | Not started |

## Outstanding requirements

| ID | Requirement | Must be done before | State |
|---|---|---|---|
| O1 | Backup and restore of PostgreSQL and Bronze, implemented and proven by a restore | Any real application data is entered | Open. The computer went off unexpectedly twice within a week (E-015) |
| O2 | After a restart of the computer the database is available again without help, with its data | Scheduled runs (Phase 6) | **Open**, see below |

O2 has two parts, and evidence for one says nothing about the other:

| Part | State |
|---|---|
| Data: PostgreSQL recovers after an unclean shutdown | Shown for a killed server, also during a load. Seen once after a real unclean shutdown, with an idle database. Still useful: a planned restart with data to compare |
| Availability: Docker and the container start by themselves | **Not met.** Docker Desktop is set not to start at sign-in, and on 2026-12-26 a person had to start it. Needs the setting switched on by the user, then a restart in which it is observed ([runbook](runbook.md#after-a-restart-of-the-computer)) |

**Built in Phase 3a**

| Area | What exists |
|---|---|
| Bronze | One Parquet file per batch, flushed and renamed when complete, with its own hash in the name |
| Recovery | `engine batch recover`, also before every import; `verify`, `list`, `abandon`. One run at a time |
| Permission | `engine source add`, `assess`, `history`, `enable`, `disable`, `list` |
| CSV import | `engine import csv`: strict reading, all reasons for a rejected row, history of changes |
| Run ledger | Runs, stages, attempts and row counts in `pipeline_runs` and `pipeline_tasks` |
| Schema | Migration 0003, applied to the project's database |

**Built in Phase 2:** environment and lock file, PostgreSQL in Docker, four logins, migrations 0001 and 0002, validated configuration, connections per role, logging with private values removed.

**Designed or prepared, but not working yet**

| Item | What is missing | Phase |
|---|---|---|
| Greenhouse, Lever, Ashby | No connector. They can be registered and assessed, and `source enable` refuses them | 3b |
| Closing and reopening of jobs | Not built. A CSV file is never complete, so it would close nothing | 3b |
| Recognizing the same job in two sources | Not built. Until then each advert has its own job | 3b |
| Limit of 20% rejected records per batch | Not built. A CSV import reports every rejected row instead | 3b |
| Rebuilding history after a parser change | The tables allow it. No command does it | 3b |
| Preferences, profile and scoring files | They are read and validated. Nothing stores them in PostgreSQL or scores with them | 4 |
| `pipeline_metrics`, `data_quality_results` | Nothing writes to them | 7 |

**Test results, 2026-12-27, in Docker**
- 309 tests pass: 96 unit, 202 integration, 11 failure injection. Eight more run only in the complete sweep below. Lint, format and type checks pass. `python -m tools.run_checks` takes 75 to 87 s.
- Every step interrupted: 655 of 655 cases ended with the data of an uninterrupted run, and so did 20 kills at random moments (E-012).
- 25 safety rules broken on purpose: all 25 caught, unchanged copy passed (E-012).
- PostgreSQL killed while loading 50,000 records: completed from Bronze (E-015).

**Known issues**
- **No backup** (O1). The database lives in one Docker volume and the Bronze files in one folder, both on one disk.
- No source is registered, and nothing was imported into the project's database. Importing needs your own permission assessment for `csv:manual`.
- A batch is held in memory: 318 MB at 10,000 synthetic records. Larger imports are estimated only, and real adverts are longer (E-013).
- A test or benchmark that is killed leaves its `engine_temp_*` databases behind ([runbook](runbook.md#tests)).
- `requirements.lock` is for Python 3.12 on Windows only.
- Server settings are PostgreSQL's defaults. Tuning waits for real workloads in Phase 7.
- Docker Desktop fails when started from inside the Claude desktop app (E-005).

**Next step:** review of the backup architecture (O1). External sources (3b) stay untouched until their own design review.

## Environment

| Item | Finding |
|---|---|
| Folder | Empty at the start; nothing was overwritten |
| Hardware | Ryzen 7 5825U, 8 cores, 13.8 GB RAM, 284 GB free on SSD |
| System | Windows 11 Home, WSL 2.6.3 with Ubuntu |
| Python | 3.12.10 (proposed), 3.11 and 3.14 also installed |
| Docker | Desktop 4.91.0, engine 29.8.0, Compose 5.5.1. Shared with other projects |
| Git | 2.54.0; the folder was not a repository |
| Missing | psql, uv, make, GitHub CLI. None is required |
