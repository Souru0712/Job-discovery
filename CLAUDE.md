# Personal Automation Engine

Current phase and open issues: `docs/progress_ledger.md`. Do not start a phase before the user approves the previous one.

## Rules
- No AI service, Claude CLI call or API key in runtime code.
- Collect only from `v_collectable_sources`. Never write a `source_permission_assessments` row yourself: a person reads the terms and decides (ADR-012). No LinkedIn scraping. Never submit applications.
- Never invent user qualifications, preferences or benchmark results. Label sample and synthetic data.
- Bronze files and history tables are append-only.
- `processing/` stays free of I/O. Only `orchestration/` imports Prefect.
- Everything that writes batches or Bronze files runs inside `ingest.pipeline_connection` (one run at a time, ADR-011).
- No real application data before backup and restore are proven (O1 in the ledger). Try things in a `temporary_database()`.
- Never log payloads, notes, salary targets or resume paths.

## When changing things
- Schema: add a migration, never edit an applied one. Steps are in `docs/runbook.md`.
- Before finishing: `.venv/Scripts/python -m tools.run_checks`.
- Ingestion or recovery changed: `python -m pytest tests/failure_injection --every-step`, and `python -m tools.check_mutants`.
- New index: measure it with and without, and add an entry to the decision log.
- Major decision: add an ADR in the existing format. Never rewrite old log entries.
- New metric: add it to `docs/metrics/metrics_catalog.csv` first.

## Environment
- Never start Docker Desktop from an agent shell. Inside the Claude desktop app it fails on its socket files; ask the user to start it (`docs/runbook.md`).
- Other projects share this Docker engine. Touch only the `automation-engine` Compose project, and never use `down -v`.
