# Runbook

Commands are for PowerShell, from the project folder. Needs Python 3.12 and Docker Desktop.

## Set up a new machine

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

| Step | Result |
|---|---|
| `requirements.lock` | The exact tested versions, verified by hash. The lock is for Python 3.12 on Windows |
| `create_env` | `.env` with random passwords. An existing file is never overwritten |
| `db bootstrap` | Logins and an empty database |
| `db migrate` | Tables, triggers and privileges |
| `db check` | Exit code 0 when connection, revision and privileges are right |

After an update of the project, run `db bootstrap`, `db migrate` and `db check` again. All three are safe to repeat.

Installing the packages took 6 minutes here; the rest takes under a minute. Every step except `create_env` can be repeated.

## Daily commands

| Task | Command |
|---|---|
| Start | `docker compose up -d --wait` |
| Stop, keep data | `docker compose stop` |
| Restart | `docker compose restart` |
| Remove the container, keep data | `docker compose down` |
| Check | `.venv\Scripts\engine db check` |
| Validate configuration | `.venv\Scripts\engine config check` |
| Import a CSV file | `.venv\Scripts\engine import csv jobs.csv`, see [csv_import.md](csv_import.md) |
| Sources and permissions | `.venv\Scripts\engine source list` |
| Newest batches | `.venv\Scripts\engine batch list` |
| Check all Bronze files | `.venv\Scripts\engine batch verify` |
| Server log | `docker compose logs --tail 50 postgres` |
| Application log | `logs\engine-<date>.jsonl` |

**Never run `docker compose down -v`.** The `-v` deletes the database volume. There is no backup yet.

### After a restart of the computer

The container starts together with Docker (`restart: unless-stopped`), unless you stopped it yourself. **Docker Desktop itself does not start:** its setting is off on this computer. Start it from the Start menu, then run `.venv\Scripts\engine db check --wait 60`.

To have it start by itself, switch on **Settings > General > Start Docker Desktop when you sign in to your computer**. It then starts after you sign in, not before. This has not been tested here yet (O2 in the [progress ledger](progress_ledger.md)).

## Tests

| Task | Command |
|---|---|
| Everything, about 1.5 minutes | `.venv\Scripts\python -m tools.run_checks` |
| Unit tests, no database | `.venv\Scripts\python -m pytest tests/unit` |
| Failure injection at every step, 4 minutes | `.venv\Scripts\python -m pytest tests/failure_injection --every-step` |
| Break safety rules on purpose, 2 minutes | `.venv\Scripts\python -m tools.check_mutants` |
| Restart and crash check | `.venv\Scripts\python -m tools.verify_persistence` |
| Infrastructure benchmark | `.venv\Scripts\python -m tests.performance.infrastructure_benchmark` |
| Ingestion benchmark | `.venv\Scripts\python -m tests.performance.ingestion_benchmark load 10000` (or `bronze`, `recovery`, `import`) |
| Index benchmark, about 2 minutes | `.venv\Scripts\python -m tests.performance.index_spike 100000` |

Tests create databases named `engine_temp_*` on the same server and drop them. They never write to the real database. A run that is killed leaves them behind; they hold only synthetic data. To see them, when no test is running:

```powershell
docker compose exec postgres psql -U postgres -c "select datname from pg_database where datname like 'engine\_temp\_%'"
```

Remove one with `docker compose exec postgres dropdb -U postgres <name>`.

`verify_persistence` interrupts the server several times within half a minute, so do not run it during other work.

## After an interruption

Nothing needs to be done: the next import repairs what an interrupted one left behind. To do it now:

```powershell
.venv\Scripts\engine batch recover
```

Exit code 1 means that a person must act. The message says on what:

| Message | Action |
|---|---|
| `Another import or recovery is running` | Wait for it. After a killed run the lock is free within seconds |
| `The file of batch ... is missing` or `was changed or damaged` | Restore that file from a backup into the same folder, then run `engine batch recover` |
| The same, and no backup has it | `engine batch abandon <batch key>`. The records of that batch are lost, unless you import the source again |
| `... is stored but not loaded` | The reason follows. The data is safe in Bronze; later batches of this source wait |
| `... belongs to a batch the database does not know: ... not registered` | The database is older than the files. Register and assess the source again, then recover |
| `... is damaged and was never registered` or `its batch is failed and its data is not loaded` | Import the source again, then move the file out of `data\bronze` |
| `... does not follow the naming of Bronze files` | Something else put a file there. Move it away |

After restoring a database, run `engine db bootstrap` first, because a restored copy lacks the rights on the database itself. Then `engine batch recover` adds the batches that are newer than the backup.

## Change the schema

1. Add `migrations/sql/<number>_<name>.sql` and `.down.sql`, and a short script in `migrations/versions/` like the existing ones. Describe new columns with `-- @column table.column text`.
2. Grant privileges on new tables in the same migration, and extend `tests/integration/test_privileges.py`.
3. Run `.venv\Scripts\engine db migrate`, then `.venv\Scripts\python -m tools.build_schema_docs`, then all checks.

Never edit a migration that has been applied. Downgrading 0001 deletes all data and is refused without `-x confirm=drop-all-data`.

## Change passwords or packages

- **Password of an engine login:** edit `.env`, then run `engine db bootstrap`.
- **Superuser password:** `.env` alone is not enough, because the server reads it only when the volume is created. Change it in the server first: `docker compose exec postgres psql -U postgres -c "\password postgres"`, then in `.env`.
- **Packages:** edit `pyproject.toml`, run `.venv\Scripts\pip-compile --generate-hashes --extra dev --strip-extras --allow-unsafe -o requirements.lock pyproject.toml`, install, and run all checks.

## Problems

| Symptom | Cause and action |
|---|---|
| `Cannot connect to 127.0.0.1:5439` | The container is not running: `docker compose up -d --wait` |
| `password authentication failed` | `.env` differs from the server: `engine db bootstrap` |
| `schema is at ..., expected ...` | `engine db migrate` |
| `the application role lacks a privilege on the database` | `engine db bootstrap` |
| Port already in use | Change `ENGINE_DB_PORT` in `.env`, then `docker compose up -d --wait` |
| Docker Desktop does not start, log mentions `sailor-ingest.sock` or `cannot be accessed by the system` | See below |

### Docker Desktop fails on its socket files

**Cause.** Docker was started by a program running inside the Claude desktop app. That app gives its programs a separate view of `%LOCALAPPDATA%`, in which Docker's existing socket files cannot be opened. The files themselves are fine.

**Action.** Quit Docker Desktop and start it from the Start menu or a normal terminal.

- Do not rename or delete `%LOCALAPPDATA%\Docker\run`. It is not needed.
- Never choose **Reset to factory defaults** in the error window. It deletes the containers and volumes of every project.

To confirm the cause, run this in a normal terminal. `Reparse Tag Value : 0x80000023` means the file is healthy:

```powershell
fsutil reparsepoint query "$env:LOCALAPPDATA\Docker\run\sailor-ingest.sock"
```
