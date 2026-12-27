# Implementation roadmap

Each phase ends when its exit test passes. A phase starts only after the previous one is reviewed.

| Phase | Delivers | Exit test |
|---|---|---|
| 0–1 Design, **approved** | Requirements, schema, decisions | Your approval |
| 2 Infrastructure, **approved** | `pyproject.toml`, lock file, Docker Compose, migrations 0001 and 0002, settings, YAML configuration, logging, logins | An empty machine reaches a migrated database with documented commands; schema tests pass in Docker; E-004 repeated there |
| 3a Local ingestion, **approved** | Command to record permission assessments; Bronze writer and `recover_batches`; CSV import to Silver | Stopping the process at each step of ADR-011 loses and duplicates nothing; Silver rebuilt from Bronze is identical; a second run changes nothing |
| Backup and restore, **approved for synthetic data** | Encrypted backup of PostgreSQL, Bronze and code; verification, external copy, isolated restore ([page](backup_design.md)). **Next**, with the user: the [external disk exercise](external_disk_exercise.md) with own keys and invented records (O1). Then signed backups ([ADR-017](decisions/ADR-017-backup-authenticity.md), O3) and protection of decrypted data (O4). Making a restored database the current one (O6) gets its own design and approval | The four conditions in [ADR-016](decisions/ADR-016-backup-and-restore.md#conditions-for-closing-o1), and O3 and O4 in the [progress ledger](progress_ledger.md#outstanding-requirements) |
| 3b External sources, **needs its own design review** | Greenhouse adapter end to end, then Lever and Ashby; closures, deduplication | Stopping the process at each step of ADR-011 loses and duplicates nothing; Silver rebuilt from Bronze is identical; a failed fetch closes nothing; a second run changes nothing |
| 4 Evaluation | Skill list, loading of configuration versions, scoring, explanations | A stored score is reproduced from its referenced versions; property tests for S1–S7 pass; skill extraction measured on 50 labelled adverts |
| 5 Applications | Commands for saving, status, interviews, resumes and match review | Full lifecycle from the command line; private data absent from logs |
| 6 Analytics and schedule | Silver export, dbt models, Excel and CSV, Prefect schedule | Seven scheduled days in a row, with a missed day caught up |
| 7 Monitoring and benchmarks | Metrics on every run, synthetic data at 10k, 100k and 1M, report | Catalog and collected metrics match; benchmarks reproducible with one command |
| 8 Hardening | Repeated restore drill, reviews of code, queries, security and documentation | Restore succeeds within the target; no open high-severity findings |

## Order of risk

1. **Text parsing.** Greenhouse gives salary and workplace type only in prose. If parsing is weak, filters and scores are weak. It is therefore measured in Phases 3 and 4, before reports are built on it.
2. **Source access.** Terms or behaviour can change. The CSV path and separate adapters limit the damage.
3. **Synthetic data at 1M jobs.** Repeated text compresses unrealistically well, so storage figures from it must not be presented as real.
