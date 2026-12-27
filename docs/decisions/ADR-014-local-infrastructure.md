# ADR-014: One pinned PostgreSQL container and four logins

Status: accepted · 2026-12-26 · Requirements: N1, N5, N7

## Problem
Every machine and every test must get the same database, data must outlive the container, and a bug in the pipeline must not be able to damage the schema or history.

## Alternatives

| Topic | Chosen | Rejected |
|---|---|---|
| Version | PostgreSQL 16.15, pinned by digest | 18: newer, but the schema was tested on 16, which is supported until November 2028. A floating tag changes without notice |
| Data | Named volume | Bind mount to a Windows folder: slow, and ownership problems |
| Login setup | `engine db bootstrap`, repeatable | Init scripts in the image run only on an empty volume, so a changed password never arrives |
| Passwords | Random, written to `.env` once | A default password in the repository |
| Locked packages | pip-tools, with hashes | uv: faster, but not installed here and nothing else needs it |

## Decision

| Login | Used by | Can |
|---|---|---|
| `postgres` | Bootstrap, test databases | Everything |
| `engine_owner` | Migrations | Change the schema of this database |
| `engine_app` | Pipeline and command line | Read and add; update current state; delete only `job_locations` and `job_skills`, which are replaced as a set |
| `engine_reader` | Reports, Power BI | Read, without private columns |

- The port is bound to `127.0.0.1`.
- Collation is `C`, which sorts the same in every image. Locale rules differ between C libraries, and a changed library can silently break text indexes.
- Data checksums are on, so disk damage raises an error.
- Passwords are hashed on the client, so they never appear in the server log.
- Tests use temporary databases on the same server, built by the same bootstrap and migrations as the real one.
- Telemetry of Prefect and dbt is switched off where the tests start them. The same settings are needed when Phase 6 runs them for real.

## Trade-offs
Four passwords to manage. Names in `C` collation sort by character code, so "Émile" sorts after "Zoe"; reports that need natural order must ask for it. Server settings are PostgreSQL's defaults and have not been tuned.

## Validation
Privilege tests compare every table with an expected matrix. `tools/verify_persistence.py` proves survival of a restart, a recreated container and a killed server.

## Reconsider when
PostgreSQL 16 nears the end of support, or a second application shares the server.

## In an interview
"The pipeline's own login cannot delete history. A bug there is a failed statement, not lost data."
