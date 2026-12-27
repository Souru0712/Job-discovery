# ADR-005: Append-only snapshots, written on change

Status: accepted · proposed and approved 2026-12-26 · Requirements: F7, F8, F13

## Problem
Know what an advert said at any time, and when it changed, closed or reopened.

## Requirements
No silent overwrites, safe replay, and storage that grows with changes rather than with days.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| Full copy every day | Very simple queries for any date | Mostly identical rows |
| SCD type 2 with `valid_to` | Familiar; fast "as of" queries | Every change updates an old row, so history is mutable |
| **Append on change, derive `valid_to`** | Rows are never touched; triggers can forbid edits | "As of" queries need a window function |
| dbt snapshots | Little code | Sees only the state at run time and depends on dbt for operational history |

## Decision
Insert a snapshot when the content hash changes, or when an advert closes or reopens. Snapshots belong to the **advert**, not the canonical job, so merging jobs never rewrites history. `v_listing_history` computes validity ranges. Triggers reject updates, deletes and truncation.

## Rationale
The unique key is advert, batch and normalizer version, not the hash. An advert that changes from A to B and back to A must produce three rows, which a unique hash would block.

## Measurement
An extra index on `(source_listing_id, observed_at)` was planned. At 300,000 synthetic snapshots it was not worth its cost, because the unique constraint already provides an index starting with the same column. It was removed. Numbers are in the [decision log](../engineering_performance_and_decision_log.md).

## Trade-offs
Window functions for historical queries, in exchange for history that cannot be edited by accident. A superuser can still disable triggers; this protects against mistakes, not attackers.

## Validation
Tests confirm that edits fail and replays do not duplicate rows. `storage_growth_mb_per_day` is tracked from Phase 3.

## Reconsider when
Adverts average more than about 50 snapshots each (measure the index again), or "as of" queries become common and slow (add a type 2 model in Gold).

## In an interview
"I made history insert-only and derived the end date. Then I benchmarked my own index, and dropped it."
