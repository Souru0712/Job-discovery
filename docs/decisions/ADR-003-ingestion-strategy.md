# ADR-003: Documented public job APIs, fetched conditionally

Status: accepted · proposed and approved 2026-12-26 · Requirements: F1, F2, F6, F8

## Problem
Find jobs automatically, using only sources where collection is permitted, with little traffic and no fragile scraping.

## Requirements
A documented basis for access, stable ids, complete listings so closures can be detected, and isolation between sources.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| **Public job-board APIs of Greenhouse, Lever and Ashby** | Documented, structured, no login, full list per company | Only companies you list; one adapter each |
| USAJOBS API | Terms explicitly allow storing and analysing the data | Needs registration with your contact details; US federal jobs only |
| Adzuna API | Broad search across employers; personal job search is a permitted use | Data must be deleted if the agreement ends, which conflicts with permanent Bronze |
| Job alert emails | Covers sites without an API | Needs mailbox access; layouts change; each sender's terms differ |
| Browser automation | Works on any site | Fragile, slow, and permission must be established per site |

## Decision
Start with Greenhouse, then Lever and Ashby, plus a CSV file for jobs you find yourself. Each company board is one entry in `sources.yaml`. The database refuses to enable a source without a reviewed terms URL and date. Fetch once a day, with ETags, at most five sources at a time.

## Rationale
All three APIs are documented for reading published jobs and need no key. A live check on 2026-12-26 returned an ETag from each, so unchanged boards cost almost nothing.

**What the documentation does not say:** these APIs are described as a way to build careers pages. None of the three pages grants or forbids personal aggregation. Greenhouse states that requests may be rate limited; Lever notes that published postings may be scraped by third parties. Low-volume personal use looks reasonable, but this is a judgement, not a stated permission. A company's own terms may also apply. You make the final decision for each board.

## Trade-offs
Reliable data and clean history, in exchange for covering only the companies you choose. Discovering unknown employers needs USAJOBS or Adzuna later.

## Validation
`pipeline_success_rate` per source, share of `not_modified` batches, and `freshness_hours`.

## Reconsider when
An API changes its terms or starts refusing requests, or the company list no longer yields enough suitable jobs.

## In an interview
"I separated 'publicly reachable' from 'permitted'. A source can't be switched on until someone records which terms they read and when, and the database enforces it."

Sources: [Greenhouse](https://docs.greenhouse.io/job-board.html), [Lever](https://github.com/lever/postings-api), [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api), [USAJOBS terms](https://developer.usajobs.gov/guides/terms-of-service), [Adzuna terms](https://developer.adzuna.com/docs/terms_of_service)

## Amended at the design review, 2026-12-26
A reviewed URL and date are no longer enough to enable a source. [ADR-012](ADR-012-source-permission.md) requires a recorded assessment for each source, and none has been made yet. The three APIs remain candidates.
