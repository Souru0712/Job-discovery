# ADR-002: Raw history in Parquet, pointers in PostgreSQL

Status: accepted · proposed and approved 2026-12-26 · Requirements: F3, F4, F13

## Problem
Sources only show the present. Raw responses must be kept so parsing mistakes can be fixed later, without bloating the operational database.

## Requirements
Immutable, replayable, traceable from any canonical value, and cheap to scan.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| **Parquet file per batch, pointer in PostgreSQL** | Compressed, immutable, readable by DuckDB; database stays small | Two stores to keep consistent; many small files over time |
| `jsonb` column in PostgreSQL | One store, one transaction | Large tables and backups; raw data mixed with operational data |
| Raw JSON files | Exact bytes, easy to open | Poor compression and no columnar scans |
| Delta Lake or Iceberg | Transactions and time travel on files | Another technology, for guarantees that append-only files already give |

## Decision
One zstd-compressed Parquet file per source and batch, partitioned by source type and date. PostgreSQL stores the path, the response hash and the record id. Bronze is written before the database.

## Rationale
Measured payloads are 13–47 KB per job, most of it description text that is rarely read again. Writing Bronze first means a failed load loses nothing.

## Trade-offs
If the process stops between the two writes, a file exists that no batch points to. It is harmless, and a check reports it. Records are re-serialized, so content is preserved but exact bytes are not. If a source's terms ever require deletion, its partition can be removed; this is the only allowed exception to immutability.

## Validation
A test rebuilds Silver from Bronze and compares results. `storage_bytes_per_record` and `backfill_throughput` are measured from Phase 3.

## Reconsider when
There are more than about 10,000 files or scans slow down because of file count (compact monthly), or several processes must write the same dataset (Iceberg or Delta).

## In an interview
"Raw data is the only thing I can't recreate, so it is written first and never changed. The database holds a pointer and a hash."

## Amended at the design review, 2026-12-26
Files carry their batch identity in name and metadata, and PostgreSQL also stores a hash of each file. Failure and recovery are defined in [ADR-011](ADR-011-bronze-postgres-consistency.md).
