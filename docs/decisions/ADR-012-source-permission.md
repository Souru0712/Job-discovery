# ADR-012: A permission assessment for each source, enforced by the database

Status: accepted · 2026-12-26 · Requirements: F2

## Problem
A public endpoint is not a permission. Someone must read the terms of each source, and the system must not collect without that.

## Requirements
Per source, by a person, with reasons, refreshed over time, and impossible to skip by mistake.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| Columns on `job_sources` (first design) | Simple | Overwritten on review, so the earlier conclusion is lost |
| A list in YAML | Easy to edit | Nothing stops code from ignoring it |
| **Append-only `source_permission_assessments`, checked by trigger** | History is kept; every write path is covered | More database logic |

## Decision
- One assessment covers one source, such as one company's board. Approving Greenhouse for one company approves nothing else.
- It records who read which terms and when, what they say about automated access and about keeping data, conditions, the decision and the reasoning.
- `prohibited` on either question cannot be approved. `not_addressed` can, with a rationale.
- `is_enabled` is refused without a current approval. A rejection disables the source at once.
- Approvals lapse on `review_due_on`. Every new batch checks again and stores the `assessment_id` it ran under.
- Scheduled runs read `v_collectable_sources` only.

No source is registered or approved today.

**Command (Phase 3).** `engine source assess` asks for each of these and shows them once more. To record them, the person types the source key. It refuses to work without a terminal, so neither a script nor a scheduled run can answer it. External sources can be assessed already, but `engine source enable` refuses them while no connector exists.

## Rationale
The check sits on the batch insert, because that is the one step every fetch must take. An approval that lapses overnight therefore stops the next fetch without anyone changing a setting.

## Trade-offs
A review per board takes a few minutes and has to be repeated. The database cannot verify that a person really read the terms; it can only require a name, a link and a reason. The terminal check stops accidents, not someone determined to get around it: whoever has the application password can insert a row directly.

## Validation
Tests cover: enabling without an assessment, an assessment for another source, prohibited use, rejection, a lapsed approval, and the reference stored on the batch. Three of these rules were broken on purpose in a copy of the schema, and the tests caught each one.

## Reconsider when
Many boards share identical terms and repeating the review adds nothing.

## In an interview
"Permission is data with a date and an author, not a comment in the code, and the database refuses to store a fetch without it."
