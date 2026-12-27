# ADR-004: Job identity and reviewable deduplication

Status: accepted · proposed and approved 2026-12-26 · Requirements: F9, F10

## Problem
One job can appear in several sources. Showing it three times is annoying; merging two different jobs hides an opportunity.

## Requirements
Combine several signals, never merge silently when unsure, keep all source records, and allow undo.

## Evidence
Three public Greenhouse boards, checked on 2026-12-26:

| Board | Posts | Posts sharing a requisition id | Groups sharing one | Groups with different titles | Posts with the same title and location as another |
|---|---|---|---|---|---|
| A | 23 | 12 | 5 | 3 | 0 |
| B | 246 | 5 | 2 | 1 | 8 |
| C | 719 | 200 | 71 | 37 | 13 |

Neither a requisition id nor title plus location identifies a job by itself.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| Match on company and title | Simple | Merges different jobs, as the table shows |
| Requisition id only | Precise-looking | Wrong for 37 of 71 groups on board C |
| **Rules for certain matches, review for the rest** | Explainable; mistakes stay visible | Some manual work |
| Trained matching model | Can be more accurate | Needs labelled pairs that do not exist yet; harder to explain |

## Decision
Merge automatically only when a link resolves to a known advert, or when company, requisition id, normalized title and location all agree across **different** sources. Fuzzy matches above 0.80 go to review and are never merged automatically in v1. Adverts within one source are never merged.

Fuzzy score = 0.5 × title + 0.2 × location + 0.3 × description similarity, compared only within the same company. The weights and the 0.80 threshold are starting guesses, not measured values.

## Rationale
A missed duplicate costs a few seconds of attention. A wrong merge can cost an application. The rules therefore favour missing duplicates.

## Trade-offs
Some duplicates will remain visible and a review queue must be worked. `previous_job_id` allows an undo, but only the latest decision per pair is stored.

## Validation
Label at least 200 candidate pairs, then measure `dedup_precision` and `dedup_recall`. Automatic fuzzy merging needs a precision of at least 0.99 on that set.

## Reconsider when
The queue regularly exceeds about 20 items a week, or the labelled set supports automatic merging above some score.

## In an interview
"I checked real data before choosing a key. Requisition ids looked ideal, but on one board more than half of the shared ids covered different titles."
