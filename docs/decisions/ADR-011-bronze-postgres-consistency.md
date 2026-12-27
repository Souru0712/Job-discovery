# ADR-011: Keep Parquet and PostgreSQL consistent without a shared transaction

Status: accepted · 2026-12-26 · Requirements: F3, F4, N1

Schema support exists since migration 0001. The Bronze writer and `recover_batches` are built in Phase 3.

## Problem
A fetch writes a Parquet file and a database row. No transaction covers both, so a crash can leave one without the other. A restored database can also be older than the files.

## Requirements
Nothing fetched is lost, nothing is loaded twice, every file can be matched to its batch without the database, and recovery needs no judgement in the common cases.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| **File first, then a state change in PostgreSQL, with self-describing files** | Simple; every crash point has one recovery | A short window where a file is not yet registered |
| Store raw data in PostgreSQL | One transaction | Rejected in ADR-002: size, and raw data mixed with operational data |
| Delta Lake or Iceberg | Atomic commits on files | Still a separate transaction from PostgreSQL |
| Two-phase commit | Exact | Files do not support it |

## Decision

**Identity.** Each batch has a `batch_key` (UUID). It is in the file name and in the Parquet metadata, together with source, attempt, response hash, ETag, collection time, completeness and record count. `batch_id` is not used for this, because a restored database hands out the same numbers again.

**States.** Batches only move forward, enforced by a trigger:

```mermaid
stateDiagram-v2
    [*] --> running: row inserted
    running --> stored: file durable, path and hash recorded
    running --> not_modified: HTTP 304 or same hash
    running --> failed: fetch error or interrupted
    stored --> loaded: Silver committed
    stored --> failed: file lost and no backup
```

**Write order**
1. Insert the batch as `running` and commit.
2. Fetch, write `<name>.tmp`, flush it to disk, rename it to `<name>.parquet`.
3. Set `stored` with path, file hash and record count, and commit.
4. Load Silver and set `loaded` in one transaction.

**Recovery.** Runs before each fetch stage and can be repeated safely:

| Failure | What is found | Recovery |
|---|---|---|
| During fetch or while writing the file | Batch `running`, no final file, perhaps a `.tmp` | Set `failed` (`Interrupted`), delete the `.tmp`, fetch again as the next attempt |
| After the rename, before step 3 | Batch `running`, final file with its `batch_key` | Check record count, compute the hash, set `stored`. No new request |
| During the load | Batch `stored`; the transaction rolled back | Load again from the file |
| Load keeps failing, for example a parser error | Batch `stored`; the error is in `pipeline_tasks` | Fix the parser and load again. The batch is never marked `failed` for this |
| Database restored from an older backup | Files whose `batch_key` is unknown | Recreate the batch rows from the metadata, then load in order of collection time |
| File missing or its hash differs | `stored` or `loaded` batch without a valid file | Error for the user. Restore the file from backup; never refetch silently, because the source has moved on |

**Retries.** A failed fetch within a run adds a row with `attempt + 1`. The failed row stays, which is what the retry rate is computed from.

## Rationale
Writing the file first means the only irreplaceable thing, the response, is safe before anything else happens. Everything after it can be repeated.

## Trade-offs
A batch passes through two commits instead of one. File hashing costs some time per batch, to be measured in Phase 3.

## Validation
Phase 2: tests for every state transition, for the immutable file reference and for retries as new attempts. A PyArrow test confirms that a file alone identifies its batch and that a truncated file is detected.
Phase 3: a test stops the process at each step and checks the recovery in the table.

## Reconsider when
Several machines write to the same store, or files move to object storage, where a rename is not atomic.

## In an interview
"There is no transaction across a file system and a database, so I ordered the writes so that each crash point leaves a state I can recognize, and made each file carry its own identity."
