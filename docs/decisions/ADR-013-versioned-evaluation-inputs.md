# ADR-013: Version profile, preferences and scoring configuration separately

Status: accepted · 2026-12-26 · Requirements: F11, F13, S7

## Problem
A score depends on the job, on what the user can do, on what the user wants, and on the weights. The first design stored the last three as one profile version, so a changed weight looked like a changed person.

## Requirements
Old evaluations are never overwritten, each one names every input, and every weight and preference is configurable.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| One combined version (first design) | One foreign key | Cannot tell why a score changed |
| Copy all inputs into each evaluation | Self-contained | Repeats private data in every row |
| **Three version tables, one foreign key each** | The cause of a change is visible; nothing is repeated | Longer unique key |

## Decision

| Input | File | Table | Contains |
|---|---|---|---|
| Job content | none | `job_listing_snapshots` | What the advert said |
| Profile | `config/profile.yaml` | `profile_versions`, `user_skills` | Skills, levels, evidence, experience |
| Preferences | `config/preferences.yaml` | `preference_versions` | Targets, weight of each preference, hard filters |
| Scoring | `config/scoring.yaml` | `scoring_config_versions` | Score split, qualification and importance weights, credit rules |
| Code | none | `ruleset_version` | Changes that no file captures |

An evaluation references all of them, and its unique key contains all of them. Changing any input adds a row. Repeating the same inputs is rejected as a duplicate.

A version is identified by a hash of its validated values, so editing comments or layout creates none. Triggers block changes to version content; only `activated_at` may change, when the user returns to an earlier configuration.

Weights have no defaults in code. A missing or misspelled one is an error.

## Rationale
"Did my score change because the job changed, because I learned something, or because I moved a weight?" becomes a query.

## Trade-offs
Changing a weight re-evaluates every open job. That is one row per job, which is small at the expected volume.

## Validation
Tests show that changing each input adds an evaluation and keeps the old one, that all references are required, and that version content cannot be edited. Loading the files into these tables, and reproducing a stored score from them, are Phase 4 work.

## Reconsider when
Evaluations grow faster than snapshots because weights change daily.

## In an interview
"Four foreign keys and a code version on every score. I can rerun any score from last month, or explain what moved it."
