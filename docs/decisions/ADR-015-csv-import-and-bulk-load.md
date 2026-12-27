# ADR-015: Strict CSV import, loaded as one set

Status: accepted · proposed 2026-12-26, approved 2026-12-27 · Requirements: F3, F4, F5, N1

## Problem
Jobs collected by hand must enter through the same path as those of any later source. Handwritten files contain mistakes, and talking to PostgreSQL once per row is slow (E-009).

## Requirements
No row disappears without a message, one bad row does not stop the others, a repeated import changes nothing, and the cost of a load does not grow with the number of round trips.

## Alternatives

| Topic | Chosen | Rejected |
|---|---|---|
| Parsing | Python's `csv` in strict mode | pandas or DuckDB: they guess types, so `00123` or `1,200` changes silently. Lenient mode: a missing quote swallows the following rows without an error |
| Unknown column | Refuse the file | Ignore it: a misspelled `salary_mn` would lose the salary quietly |
| Bad row | Reject it with all reasons, load the rest | Refuse the file: one typo blocks everything |
| Identity | `external_id`, otherwise the hash of the cleaned link | Title and company: E-002 shows that they repeat |
| Loading | `COPY` into a temporary table, then one statement per target table | One statement per row, measured in E-013 |
| Order | Oldest batch first; a waiting batch blocks later ones of its source | Load whatever is ready: an older file could overwrite newer values |

## Decision
- The file becomes a Bronze batch like any response. Everything after that is shared with later sources.
- Validation follows the limits of the tables, including the size of index entries. Otherwise one row could pass validation, fail in PostgreSQL and hold back every later batch.
- Reasons name the column and the rule, never the value, because they are stored and logged.
- A load is one transaction. It counts the adverts that are present afterwards and rolls back if one is missing.
- The application login may create temporary tables in this database (`engine db bootstrap`) and use the number sequence of `job_listings` (migration 0003).

## Not included
Closing jobs, recognizing the same job in two sources, and rebuilding history after a parser change belong to later steps. Until then each advert has its own job.

## Trade-offs
- Strictness costs the user a correction where a lenient import would guess.
- The set-based statements are harder to read than a loop. They live in one file, `storage/silver.py`.
- A batch is held in memory. E-013 has the measured sizes, and an estimate for larger ones with its assumptions.

## Validation
Property tests feed random files through parsing and random rows through a real database: every record is loaded or rejected, never lost, and none blocks its batch. Failure tests are described in ADR-011.

## Reconsider when
A file does not fit in memory, or a source needs merging across batches.

## In an interview
"I validate against the limits of the database before loading, because a row that only fails inside the transaction would block the whole batch, and every batch after it."
