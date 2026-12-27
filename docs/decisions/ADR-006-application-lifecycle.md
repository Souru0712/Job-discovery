# ADR-006: Application lifecycle as an event log enforced by the database

Status: accepted · proposed and approved 2026-12-26 · Requirements: F14, F15, F17

## Problem
Track each application's progress without losing earlier states or allowing impossible ones.

## Requirements
Full history, validated transitions, several interviews per application, corrections for mistakes, and human approval for submission.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| Status column | Simple | Loses history |
| Status column plus history written by the application | Common | The two can disagree if any code path forgets one |
| Events only, status computed | Single source of truth | Every list query must find the latest event |
| **Events, with a status cache maintained by a trigger** | Fast reads; cannot drift; rules hold for every client | Logic in the database is less visible than Python |

## Decision
Inserting an event is the only way to change status. A trigger locks the application, checks the transition table, and updates `applications.current_status`. Writing that column directly fails. Mistakes are fixed by a `correction` event that requires a note.

Applications begin at `saved`, or at `applied` for jobs applied to elsewhere. `discovered` and `evaluated` are derived in `v_opportunity_stage`; see the reasons in [requirements](../requirements.md#where-this-differs-from-the-brief).

An event with status `applied` must come from a person. The system never submits applications in v1.

## Rationale
This is the one place where denormalization needs a guarantee, and the trigger provides it. Transitions are rows, so changing them is a data migration, not a code change.

## Trade-offs
A trigger is hidden behaviour, so it is short, documented and covered by tests. The list of final statuses appears twice, in the table and in a partial index; a test fails if they differ.

## Validation
Schema tests cover valid, invalid, stale, corrected and direct changes. Gold models use the events to compute conversion and time in stage.

## Reconsider when
Rules start to depend on data outside the application, for example calendars. They would then belong in Python.

## In an interview
"The event log is the truth and the status column is a cache. Only the trigger can write the cache, so they can't disagree."
