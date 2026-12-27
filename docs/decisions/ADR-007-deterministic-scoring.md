# ADR-007: Deterministic scoring that admits what it does not know

Status: accepted · proposed and approved 2026-12-26 · Requirements: F11, F12, F13, S1–S7

## Problem
Rank jobs by preference and by qualification, explain every result, and stay honest when adverts leave information out.

## Requirements
Two separate scores, visible skill gaps, configurable weights and filters, reproducible results, and no AI model.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| Keyword count | Trivial | Rewards long adverts; explains nothing |
| **Weighted rules with coverage** | Explainable, testable, configurable | Needs a skill list and chosen weights |
| Text embeddings | Finds related wording | Hard to explain; similarity is not qualification |
| Language model | Reads nuance | Cost, varying results, and breaks the independence requirement |

## Decision

**Preference.** Each configured dimension (role, title, location, workplace, salary, seniority, employment type, company) gives a sub-score from 0 to 1, or unknown.

**Qualification.** Two dimensions: skills (default weight 0.8) and years of experience (0.2). Education requirements are not extracted in v1.

- Credit for a skill = min(1, your level ÷ required level) × evidence factor. The factor is 1 with evidence and 0.5 without.
- Importance weights: required 1.0, unspecified 0.7, preferred 0.3.
- When the advert gives no level, intermediate is assumed and `is_level_assumed` is set.

Every number above is a configurable default and a judgement, not a measured value.

## Worked example (sample data)

| Requirement | Importance | Needed | Sample user | Credit | Gap |
|---|---|---|---|---|---|
| Python | required | 2, assumed | 2, with evidence | 1.0 | met |
| Spark | required | 2, assumed | 1, with evidence | 0.5 | insufficient_proficiency |
| Kafka | preferred | 2, assumed | not listed | 0 | missing |
| Experience | n/a | 3 years | 2 years | 0.67 | partial |

- Skills: (1 × 1.0 + 1 × 0.5 + 0.3 × 0) ÷ 2.3 = 0.652
- Qualification: 100 × (0.8 × 0.652 + 0.2 × 0.667) = **65.51**, coverage 1.0

| Preference | Weight | Sub-score |
|---|---|---|
| Role category matches | 3 | 1.0 |
| Remote wanted, hybrid offered | 2 | 0.5 |
| Location matches | 2 | 1.0 |
| Salary not stated | 3 | unknown |

- Preference: 100 × (3 + 1 + 2) ÷ 7 = **85.71**, coverage 7 ÷ 10 = 0.7
- If the salary were known, the score would lie between **60.0 and 90.0**, and the report shows that range.
- Overall at 50/50: **75.61**

## Rationale
Leaving unknowns out of the average avoids punishing adverts for missing data. Showing coverage avoids hiding it.

Qualification is defined as 100 × (1 − weighted gap), so a larger gap cannot raise it. One consequence needs care: the gap is relative. A job with one extra, partly met requirement can score slightly higher if that requirement is met better than the job's average. Adding a completely missing skill never raises the score.

## Trade-offs
Quality depends on the skill list, and requirements phrased unusually will be missed. The score orders a list; it does not estimate the chance of an interview.

## Validation
Property-based tests in Phase 4: lowering any skill level never raises the score, adding a missing skill never raises it, and scores stay within 0–100. Skill extraction is measured against at least 50 hand-labelled adverts.

## Reconsider when
Extraction recall stays below about 0.8 after improving the skill list, or about 30 recorded outcomes show no relation between score and interviews.

## In an interview
"The score comes with coverage. A 90 based on 40% of the data is shown differently from a 90 based on all of it."

## Amended at the design review, 2026-12-26
Preferences and scoring weights became separate versions from the profile; see [ADR-013](ADR-013-versioned-evaluation-inputs.md). Every number above now lives in `config/scoring.yaml`, without defaults in code.
