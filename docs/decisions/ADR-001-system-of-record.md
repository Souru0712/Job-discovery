# ADR-001: PostgreSQL as the system of record

Status: accepted · proposed and approved 2026-12-26 · Requirements: F4, F9, F13, F14, N1

## Problem
Jobs, evaluations and applications need one authoritative store that stays consistent while a scheduled pipeline and a person change it.

## Requirements
Foreign keys, transactions, concurrent writers, rules enforced in the database, and query plans that can be inspected.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| **PostgreSQL** | Strong constraints, triggers, partial indexes, roles, `EXPLAIN ANALYZE`; common in industry | A server to run; needs Docker on this machine |
| SQLite | No server, one file, simple backup | One writer at a time, weaker typing, no roles |
| DuckDB | Excellent for analysis, already in the stack | Built for analytical scans; one writing process at a time |

## Decision
PostgreSQL in Docker Compose for operational data. DuckDB is used for analysis only.

## Rationale
The lifecycle and history rules are enforced by constraints and triggers, so a bug in one script cannot corrupt history. The schema tests exercise this. By data volume alone SQLite would be enough: a single user, a few hundred thousand rows and no remote access. Choosing PostgreSQL is also a deliberate learning goal, and that is stated here rather than presented as a performance need.

## Trade-offs
We gain integrity rules and realistic operations practice. We accept a running container, about 1 GB of memory and a separate backup process.

## Validation
`tests/integration/test_schema.py`; `query_latency_ms` at three dataset sizes in Phase 7.

## Reconsider when
The tool must be shared as a single file or run where Docker is not available (SQLite), or several users need remote access (managed PostgreSQL).

## In an interview
"I chose PostgreSQL for integrity, not size. SQLite would have handled the volume. I wanted invalid status changes and history edits to be impossible, whichever script runs."
