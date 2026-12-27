# ADR-009: Prefect outside the application, with our own run ledger

Status: accepted · proposed and approved 2026-12-26 · Requirements: F6, F19, F20, N2

## Problem
Run stages in order every day, retry temporary failures, and keep a run history for years.

## Requirements
Works on Windows, recovers after the computer was off, and does not tie the code to one orchestrator.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| Windows Task Scheduler only | Built in | No stage-level retries or run view |
| **Prefect, local server** | Plain Python, retries, web view, runs on Windows | Two background processes must be running |
| Airflow | The most common choice in industry | Not supported natively on Windows; heavier |
| Dagster | Strong data-asset model | Similar effort, and not in the approved stack |

## Decision
Prefect flows in `orchestration/` call plain functions. Retries are defined only there, so they never multiply. Task Scheduler starts Prefect at logon. Our own `pipeline_runs` and `pipeline_tasks` record history.

## Rationale
Our tables duplicate part of what Prefect stores, on purpose. They hold row counts and code versions, survive a Prefect reset, and also cover runs started without Prefect.

## Trade-offs
Two places describe a run, linked by `orchestrator_run_id`. Runs happen only while the computer is on.

## Validation
A test runs the flow without a Prefect server. `pipeline_success_rate`, `retry_rate` and `sla_compliance` come from our tables.

## Reconsider when
The pipeline moves to a server or a team, or must run while this computer is off.

## In an interview
"The orchestrator decides when; the application decides what. I could replace Prefect by rewriting one folder."
