# Personal Automation Engine

A local data platform that collects job listings from permitted sources, keeps their history, removes duplicates, scores them against a configurable profile, and tracks applications. It runs without any AI service.

**Status:** the database, configuration, logging and command line exist (Phase 2). Nothing is collected, scored or reported yet. See the [progress ledger](docs/progress_ledger.md).

## Quick start

PowerShell, with Python 3.12 and Docker Desktop. The [runbook](docs/runbook.md) explains each step and covers stopping, restarting, testing and problems.

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install --require-hashes -r requirements.lock
.venv\Scripts\python -m pip install --no-deps -e .
.venv\Scripts\python -m tools.create_env
docker compose up -d --wait
.venv\Scripts\engine db bootstrap
.venv\Scripts\engine db migrate
.venv\Scripts\engine db check
```

## Layout

| Path | Contents |
|---|---|
| `src/automation_engine/core` | Settings, YAML configuration, logging, errors |
| `src/automation_engine/storage` | Connections, bootstrap, migrations |
| `migrations/sql` | The schema and privileges, as plain SQL |
| `config` | Scoring weights, and sample preferences and profile |
| `tests` | Unit, integration and performance tests |
| `tools` | Environment file, generated documents, all checks, persistence check |

## Documentation

1. [Design review](docs/design_review.md): main choices, outcome, decisions still needed
2. [Requirements](docs/requirements.md), [architecture](docs/architecture.md), [pipeline contracts](docs/pipeline_documentation.md)
3. Data model: [conceptual ERD](docs/diagrams/conceptual_erd.md), [logical ERD](docs/diagrams/logical_erd.md), [data dictionary](docs/data_dictionary.md)
4. [Decision records](docs/decisions/), [performance and decision log](docs/engineering_performance_and_decision_log.md), [metrics catalog](docs/metrics/metrics_catalog.csv)
5. [Roadmap](docs/roadmap.md)
