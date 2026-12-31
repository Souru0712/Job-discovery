# Personal Automation Engine

A local data platform that collects job listings from permitted sources, keeps their history, removes duplicates, scores them against a configurable profile, and tracks applications. It runs without any AI service.

**Status:** jobs can be imported from a CSV file, with raw files, history and recovery after interruptions (Phase 3, local part). No external source is connected, and nothing is scored or reported yet. Encrypted backup and an isolated restore work with synthetic data on one disk. A restore from an external disk has not been shown, so do not enter real data yet. See the [progress ledger](docs/progress_ledger.md).

## Quick start

PowerShell, with Python 3.12 and Docker Desktop. The [runbook](docs/runbook.md) explains each step and covers stopping, restarting, testing and problems.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install --require-hashes -r requirements.lock
.venv\Scripts\python -m pip install --no-deps -e .
.venv\Scripts\python -m tools.create_env
git config core.hooksPath .githooks
docker compose up -d --wait
.venv\Scripts\engine db bootstrap
.venv\Scripts\engine db migrate
.venv\Scripts\engine db check
```

Then see [importing jobs from a CSV file](docs/csv_import.md).

## Layout

| Path | Contents |
|---|---|
| `src/automation_engine/core` | Settings, YAML configuration, logging, errors, encryption |
| `src/automation_engine/cli` | The `engine` command |
| `src/automation_engine/ingestion` | Collectors: CSV |
| `src/automation_engine/processing` | Validation and normalization, without I/O |
| `src/automation_engine/storage` | Connections, bootstrap, migrations, Bronze files, batches, loading |
| `src/automation_engine/workflows` | Import, recovery, backup |
| `src/automation_engine/monitoring` | Run ledger |
| `migrations/sql` | The schema and privileges, as plain SQL |
| `config` | Scoring weights, and sample preferences and profile |
| `tests` | Unit, integration, failure-injection and performance tests |
| `tools` | Environment file, generated documents, all checks, check before a push, persistence check, mutation check, restore drill |

## Documentation

1. [Design review](docs/design_review.md): main choices, outcome, decisions still needed
2. [Requirements](docs/requirements.md), [architecture](docs/architecture.md), [pipeline contracts](docs/pipeline_documentation.md), [backup and restore](docs/backup_design.md), [external disk exercise](docs/external_disk_exercise.md)
3. Data model: [conceptual ERD](docs/diagrams/conceptual_erd.md), [logical ERD](docs/diagrams/logical_erd.md), [data dictionary](docs/data_dictionary.md)
4. [Decision records](docs/decisions/), [performance and decision log](docs/engineering_performance_and_decision_log.md), [metrics catalog](docs/metrics/metrics_catalog.csv)
5. [Roadmap](docs/roadmap.md)
