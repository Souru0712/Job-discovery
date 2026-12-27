# Requirements, version 1

Status: approved 2026-12-26, with the review decisions included. IDs are referenced by ADRs, tests and the roadmap.

## Scope

The system discovers software and data jobs from permitted sources, keeps the original data, merges duplicates, scores each job against a configurable profile, and tracks applications. It measures itself and runs without Claude or any AI model.

**Out of scope for v1:** LinkedIn or other prohibited scraping, automatic application submission, AI-based scoring, currency conversion, LeetCode automation, multi-user support, cloud deployment.

## Functional requirements

| ID | Requirement | Acceptance test | Phase |
|---|---|---|---|
| F1 | Role categories, sources, skills, weights and filters come from configuration | Adding a category to YAML classifies new jobs into it with no code or schema change | 2–4 |
| F2 | A source is collected only while a person's permission assessment for that source approves it | Enabling an unassessed source, or fetching after the approval lapses, fails at the database | 2–3 |
| F3 | Every fetched record is preserved before it is interpreted | Silver can be rebuilt from Bronze with the network disabled | 3 |
| F4 | Each batch records identity, source, attempt, time, outcome and row counts, and can be retried | `records_fetched = records_accepted + records_rejected` for every loaded batch; stopping the process at any step loses and duplicates nothing | 2–3 |
| F5 | Malformed records are quarantined with a reason, and the rest of the batch continues | A batch with one bad record loads the others and creates one reject | 3 |
| F6 | One failing source does not stop the others | A run with one unreachable board ends as `partial` | 3 |
| F7 | First seen, last seen, changes, closure and reopening are tracked per advert | Replaying a scripted sequence of fetches reproduces the expected history | 3 |
| F8 | A job is closed only after repeated absence from complete fetches | A failed or empty fetch closes nothing | 3 |
| F9 | Adverts of the same job map to one canonical job, and all source records are kept | The same job in two sources gives one `job_listings` row and two `source_listings` rows | 3 |
| F10 | Uncertain duplicates wait for review, and an accepted merge can be undone | A fuzzy match creates a pending candidate and no merge | 3 |
| F11 | Preference score, qualification score and skill gaps are separate results | See scoring rules S1–S7 | 4 |
| F12 | Hard filters exclude jobs and say why | An excluded job names the filter that failed | 4 |
| F13 | Each score can be explained and reproduced later | Re-running with the stored snapshot, profile, preference, scoring and ruleset versions gives the same score; changing one adds an evaluation | 4 |
| F14 | Application status changes are validated and never overwritten | Invalid transitions fail; history shows every step | 5 |
| F15 | An application can have many interviews, follow-ups and notes | Two interview events leave the status unchanged | 5 |
| F16 | Resume versions are preserved and linked to applications | A registered file that later changes on disk is detected by hash | 5 |
| F17 | Only a person can record an application as submitted | A system event with status `applied` fails at the database | 5 |
| F18 | Gold datasets, Excel and CSV exports, and Power BI-readable files are produced | Outputs open in Excel and Power BI while the pipeline runs | 6 |
| F19 | The daily flow is scheduled and catches up after the computer was off | A missed day is collected at the next start, without duplicates | 6 |
| F20 | Every run records duration, row counts, quality results and metrics | A run without metrics fails its own completeness check | 7 |

## Scoring rules

| ID | Rule |
|---|---|
| S1 | Preference and qualification scores are independent. Neither feeds the other. |
| S2 | `score = 100 × Σ(weight × sub-score) / Σ(weight)`, over dimensions with known data only. |
| S3 | Coverage is the share of total weight with known data. The true score lies between `score × coverage` and `score × coverage + 100 × (1 − coverage)`; reports show that range. |
| S4 | With no known data the score is null, never 0, 50 or 100. A null in either score makes the overall score null. |
| S5 | Qualification equals `100 × (1 − weighted gap)`, so a larger weighted gap always gives a lower score. |
| S6 | Unknown data never fails a hard filter by default. The job is kept and flagged `unknown`; each filter can be configured to exclude instead. |
| S7 | Weights are configured, must be non-negative with a positive sum, and are normalized to 1. |

Details and a worked example are in [ADR-007](decisions/ADR-007-deterministic-scoring.md).

## Non-functional requirements

| ID | Requirement | Target | Basis |
|---|---|---|---|
| N1 | Idempotency | Repeating any stage leaves row counts and values unchanged | Hard requirement |
| N2 | Independence | No AI service or Claude process is needed at runtime | Hard requirement |
| N3 | Daily run duration | Under 10 minutes for 50 boards | Estimate; measure in Phase 3 |
| N4 | Recovery point | 24 hours for application data | Target, not shown. No regular backup exists. Definition on the [backup page](backup_design.md#measuring-rpo-and-rto) |
| N5 | Recovery time | 30 minutes | Target, not shown. Parts measured with synthetic data on this computer (E-019); not from an external disk |
| N6 | Memory | Under 6 GB for the whole system | The machine has 13.8 GB |
| N7 | Confidentiality | Resumes, notes, salary targets and secrets never appear in Git or logs | Hard requirement |
| N8 | Scale | Works at 10,000, 100,000 and 1,000,000 synthetic records | Benchmarked in Phase 7 |

## Where this differs from the brief

| Brief | Proposal | Reason |
|---|---|---|
| Lifecycle starts Discovered → Saved → Evaluated | An application starts at Saved. Discovered and Evaluated are derived from the job and shown in `v_opportunity_stage` | Every job is discovered and evaluated automatically, before anyone saves it. Storing those as application statuses would create an application row for every job, and the two copies could disagree |
| `job_sources` holds source listings | `job_sources` is the registry of endpoints; `source_listings` holds adverts | The brief asks for three distinct concepts, and one table cannot hold both an endpoint and its adverts |
| `source_records` in PostgreSQL | Bronze Parquet is the record ledger; PostgreSQL keeps `bronze_record_id` | Avoids storing each payload twice |
| `source_mappings` | A foreign key on `source_listings`, with decisions in `job_match_candidates` | Each advert maps to exactly one job at a time |
| `job_preferences` | `preference_versions`, separate from `profile_versions` and `scoring_config_versions` | A score can only be reproduced if every input is versioned; separate versions show which one changed it |
| `user_experience` | `total_experience_years` on the profile and `years` on each skill | Enough for v1 scoring; a table would have no reader |
| Playwright in the stack | Not installed in v1 | All proposed sources have documented APIs. It is added when a permitted source needs a browser |
