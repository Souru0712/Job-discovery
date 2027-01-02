# Personal Automation Engine

Current phase and open issues: `docs/progress_ledger.md`. Do not start a phase before the user approves the previous one.

## Rules
- No AI service, Claude CLI call or API key in runtime code.
- Collect only from `v_collectable_sources`. Never write a `source_permission_assessments` row yourself: a person reads the terms and decides (ADR-012). No LinkedIn scraping. Never submit applications.
- Never invent user qualifications, preferences or benchmark results. Label sample and synthetic data.
- Bronze files and history tables are append-only.
- `processing/` stays free of I/O. Only `orchestration/` imports Prefect.
- Everything that writes batches or Bronze files runs inside `ingest.pipeline_connection` (one run at a time, ADR-011).
- No real application data before O1, O3 and O4 in the ledger are closed. Drills use synthetic data until then, from the separate system of `tools/backup_test.py`. Never put synthetic records into `automation_engine`. Try things in a `temporary_database()`.
- Never log payloads, notes, salary targets or resume paths.

## Publishing
- **This repository is public**, by decision of the user (E-028). Whatever is pushed can be read and copied by anyone, for good. `.githooks/pre-push` stops a push that contains a password, a private key or an ignored file, and every push to another public repository. Never bypass it (`--no-verify`, another `core.hooksPath`), not even to finish a task: tell the user what it found.
- Findings about this computer's protection and the user's own values go into `local/`, which Git ignores: BitLocker status, where keys are kept, where decrypted data was left, results of the user's exercises. In tracked files write only the rule and "met" or "not met". The check cannot recognize such text, so read the staged diff for it.
- Older documents and commits still describe the state of this computer. Add nothing to that. Rewriting published history needs the user's approval.

## When changing things
- Schema: add a migration, never edit an applied one. Steps are in `docs/runbook.md`.
- Before finishing: `.venv/Scripts/python -m tools.run_checks`.
- Ingestion, recovery or backup changed: `python -m pytest tests/failure_injection --every-step`, and `python -m tools.check_mutants`.
- New index: measure it with and without, and add an entry to the decision log.
- Major decision: add an ADR in the existing format. Never rewrite old log entries.
- New metric: add it to `docs/metrics/metrics_catalog.csv` first.

## Environment
- Never start Docker Desktop from an agent shell. Inside the Claude desktop app it fails on its socket files; ask the user to start it (`docs/runbook.md`).
- Other projects share this Docker engine. Touch only the Compose projects `automation-engine`, `automation-engine-drill` and `automation-engine-backup-test`. Never use `down -v`; only `tools/restore_drill.py` and `tools/backup_test.py` do, each for its own project.
- `docker exec` into a PostgreSQL container: one process per call, no shell pipelines. A killed child process restarts the server (E-017, E-020). `compose.yaml` stays without `init: true` until the user approves it (O5).
- Backup keys belong to the user. Tests make throwaway keys. Never ask for, read or print a real private key.
