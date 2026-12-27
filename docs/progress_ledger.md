# Progress ledger

## Status on 2026-12-26: Phase 2 approved

| Phase | State |
|---|---|
| 0–1 Design | Approved on 2026-12-26 with eight decisions |
| 2 Infrastructure | Approved on 2026-12-26, subject to a final check of Git contents and tests, which passed before the commit |
| 3 Ingestion | Approved for the local parts only: Bronze writer, batch recovery, permission command, CSV import. External sources need a separate review of design and permissions |
| 4 and later | Not started |

## Outstanding requirements

| ID | Requirement | Must be done before | State |
|---|---|---|---|
| O1 | Backup and restore of PostgreSQL and Bronze, implemented and proven by a restore | Any real application data is entered | Not started |
| O2 | The container and its data survive a restart of Docker Desktop and of the computer | Scheduled runs (Phase 6) | Not tested. Needs a moment when your other containers may stop |

**Built in Phase 2**

| Area | What exists |
|---|---|
| Environment | `pyproject.toml`, `requirements.lock` with hashes, `tools/create_env.py`, runbook |
| PostgreSQL | `compose.yaml`: 16.15 pinned by digest, named volume, health check, local port only |
| Logins | Repeatable `engine db bootstrap` with owner, application and read-only logins |
| Schema | Migration 0001 (30 tables, 9 functions, 3 views) and 0002 (privileges), both reversible |
| Configuration | Validated `.env` settings; validated YAML for scoring, preferences and profile |
| Connectivity | Connections per role with limits and startup retry; `engine db check` |
| Logging | JSON file per day and console output, with private fields, secrets and database row values removed |

**Designed or prepared, but not working yet**

| Item | What is missing | Phase |
|---|---|---|
| Recovery between Parquet and PostgreSQL | The schema enforces the states. The Bronze writer and `recover_batches` do not exist | 3 |
| Permission assessments | The database enforces them. There is no command to record one, and no source is registered | 3 |
| Preferences, profile and scoring files | They are read and validated. Nothing stores them in PostgreSQL or scores with them | 4 |
| Run ledger and metrics tables | Nothing writes to them | 3, 7 |

**Test results, 2026-12-26**
- 179 tests pass: 28 unit, 151 integration against PostgreSQL in Docker. Lint, format and type checks pass. `python -m tools.run_checks` takes about a minute.
- Tests were checked by breaking nine rules one at a time in a copy; every break was detected.
- Restart, recreated container and `kill -9`: committed data intact (E-011).
- The runbook's setup was run in an empty folder with only the files Git would track, as a second Compose project. Setup, repeated bootstrap and migration, stop, start, `down` and `up`, and both password changes worked. Installing packages took 6 minutes, everything after it about 20 seconds.

**Known issues**
- **No backup** (O1). The database lives in one Docker volume on one disk.
- A restart of Docker Desktop or of the computer is untested (O2). The container is configured to start again.
- `requirements.lock` is for Python 3.12 on Windows only.
- Server settings are PostgreSQL's defaults. Tuning waits for real workloads in Phase 7.
- Docker Desktop fails when started from inside the Claude desktop app (E-005).

**Next step:** the local parts of Phase 3.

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
