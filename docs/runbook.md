# Runbook

Commands are for PowerShell, from the project folder. Needs Python 3.12 and Docker Desktop.

## Set up a new machine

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

| Step | Result |
|---|---|
| `requirements.lock` | The exact tested versions, verified by hash. The lock is for Python 3.12 on Windows |
| `create_env` | `.env` with random passwords. An existing file is never overwritten |
| `core.hooksPath` | Every push is [checked](#push-to-github) first. Git does not copy this setting, so each clone needs it |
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

**Never run `docker compose down -v`.** The `-v` deletes the database volume.

### After a restart of the computer

The container starts together with Docker (`restart: unless-stopped`), unless you stopped it yourself. **Docker Desktop itself does not start:** its setting is off on this computer. Start it from the Start menu, then run `.venv\Scripts\engine db check --wait 60`.

To have it start by itself, switch on **Settings > General > Start Docker Desktop when you sign in to your computer**. It then starts after you sign in, not before. This has not been tested here yet (O2 in the [progress ledger](progress_ledger.md)).

## Push to GitHub

`git push` first starts `tools/check_push.py`, which takes a few seconds and needs the internet. It stops the push if

| Message | Action |
|---|---|
| `... is public` | Only this project's own repository is public on purpose (E-028). Is the address right? If so, make that repository private on GitHub, under **Settings > Danger Zone > Change visibility** |
| `contains a password, a private key or an access token` | If the commit was pushed before, change that password or key now: everyone can have read it. It is in the history, so deleting it in a new commit does not help. A commit that was never pushed can still be taken back |
| `is a file that .gitignore keeps out of Git` | The same: take back the commit that added it |
| `not known`, `could not be asked`, `could not be searched` | The check could not be made, so nothing was sent. Try again |

It searches everything the pushed commits contain, also what was deleted later, for the current passwords and for the usual forms of keys. **It does not recognize private text**, such as a note about how this computer is protected. Such notes belong into the folder `local`, which Git ignores. The repository is public, so read `git diff --staged` before every commit.

The check runs on this computer, so it helps against mistakes and not against somebody who wants to avoid it. It does not notice that a private repository is made public later.

## Backup

**State:** tested with synthetic data, throwaway keys and the internal disk only. A restore from an external disk has **not** been shown ([comparison](backup_design.md#what-has-been-shown-and-what-has-not)).

Until O1, O3 and O4 in the [progress ledger](progress_ledger.md#outstanding-requirements) are closed:
- Enter no real personal data, and use synthetic data for every drill.
- Do not rely on a real backup. Nothing proves yet who made it.

To try backup and restore with invented records, follow the [external disk exercise](external_disk_exercise.md). It uses a separate server and never the real database. The commands below are for the real system.

### Prepare keys and folders, once

Do this in your own terminal. Never paste a private key into a chat, a file of this project or `.env`. Below, `E:` is a removable stick for keys and `F:` an external disk for backups.

```powershell
.venv\Scripts\engine backup keys create --out E:\working.key
```

```powershell
.venv\Scripts\engine backup keys create --out E:\recovery.key
```

Open the files with Notepad. Put the one line of `working.key` that starts with `AGE-SECRET-KEY-` into your password manager, not the whole file: pasted later, its other lines would run as commands and show the key. Write the same line of `recovery.key` on paper, or keep it on a stick in another place than the backup disk. Then prepare both folders with the two **public** keys, which start with `age1`:

```powershell
.venv\Scripts\engine backup init C:\Backups\engine --public-key <first> --public-key <second>
```

```powershell
.venv\Scripts\engine backup init F:\engine --kind external --public-key <first> --public-key <second>
```

Add `ENGINE_BACKUP_DIR=C:\Backups\engine` to `.env`.

### Regularly

| Task | Command |
|---|---|
| Create and read again | `.venv\Scripts\engine backup create` |
| Copy to the external disk | `.venv\Scripts\engine backup copy F:\engine` |
| Check the external copy, best after reconnecting the disk | `.venv\Scripts\engine backup verify --folder F:\engine` |
| See what is created, verified, copied and restored | `.venv\Scripts\engine backup list` |
| Prove that a backup can be restored | `.venv\Scripts\python -m tools.restore_drill F:\engine` |

The drill takes about half a minute for small data. With `--full` it also installs all packages, which takes minutes and needs the internet. It asks for the key and does not show it. Fetch the key from where it is kept, so that the drill tests this too; `--key-file` reads it from a file instead. It never touches the main database and removes only what it created itself.

Nothing deletes old backups. To remove one, delete its folder under `backups\`. Never delete anything under `bronze\`, because other backups need it.

| Message | Action |
|---|---|
| `Another command is using ...` | Wait for it. After a crash the folder is free at once |
| `Another import or recovery is running` | Repeat when the import has ended |
| `contains a password or a private key` | Remove it from the configuration file, or change that password. It stays in the Git history |
| `not in the backup, because it is missing` or `damaged` | A Bronze file is lost. The rest of the backup is good. See [After an interruption](#after-an-interruption) |
| `was changed or damaged`, `is missing` | The backup cannot be trusted. Create a new one. For a copy, run `backup copy` again, which repairs shared files; a damaged file under `backups\` stays damaged |
| `Changes that are not committed to Git are not in the backup` | Commit, if they matter |
| The drill fails with `` `engine batch recover` failed with the restored code `` | An import was unfinished when the backup was made, and recovery cannot finish it. The reason follows. Run `engine batch recover` in the original system, act on its message as described [below](#after-an-interruption), then make a new backup |
| The drill fails with `connection timeout expired` | Probably the computer was too busy or too slow; the cause is not proven (E-025). This says nothing about the backup. Plug the laptop in, close other heavy programs, and note power mode and free memory. Then repeat the drill. If it fails again on an idle computer, the explanation is wrong and needs a new look |
| `The drill left something behind` | `docker compose -p automation-engine-drill down -v`. The `-v` is safe for this project name only |

### Remove decrypted data

A drill removes everything it decrypted, also after an error. If it was killed or the computer went off, run the drill again, or do it by hand:

```powershell
docker compose -p automation-engine-drill down -v
```

```powershell
Remove-Item -Recurse -Force "$env:TEMP\automation-engine-drill-*"
```

This deletes the data but does not overwrite it. What that means is on the [backup page](backup_design.md#decrypted-data-in-a-drill).

### Open a backup without this project

Needs the [age program](https://github.com/FiloSottile/age), a key file and, for the dump, any PostgreSQL 16. `<b>` is the folder `backups\<backup id>`.

```powershell
age -d -i E:\recovery.key -o manifest.json <b>\manifest.json.age
```

```powershell
age -d -i E:\recovery.key -o database.dump <b>\database.dump.age
```

```powershell
age -d -i E:\recovery.key -o repository.bundle <b>\repository.bundle.age
```

`git clone repository.bundle` returns the code. `pg_restore --list database.dump` shows what the dump contains. Each entry of `bronze_files` in `manifest.json` names a Bronze file (`path`) and where it is in the backup folder (`stored_as`), to be opened in the same way.

These files are not encrypted any more, and none of the clean-up above knows them. Delete them afterwards. **Making restored data the current data is not built and not reviewed**, so there are no steps for it here. After a real loss, keep the old volume and all backups unchanged until it is.

### Keys that are lost or stolen

| Event | Action |
|---|---|
| One is lost | Create a new pair, prepare new folders with it and the remaining key, make a new backup. Keep the old folders |
| Both are lost | The old backups are lost for good. If the system still runs, prepare new folders with new keys and make a backup at once |
| One is stolen | New keys, new folders, new backup. Then delete the old folders yourself |

### Rebuild secrets

A backup contains no password. On a new computer, `tools.create_env` makes new ones and `engine db bootstrap` applies them. Nothing in the data depends on the old ones.

## Tests

| Task | Command |
|---|---|
| Everything, 4 to 6 minutes; 14 in one run on battery (E-025) | `.venv\Scripts\python -m tools.run_checks` |
| Unit tests, no database | `.venv\Scripts\python -m pytest tests/unit` |
| Failure injection at every step, 12 to 21 minutes | `.venv\Scripts\python -m pytest tests/failure_injection --every-step` |
| Break safety rules on purpose, 9 minutes | `.venv\Scripts\python -m tools.check_mutants` (`backup:` as argument checks only those of the backup) |
| Synthetic system for the backup exercise | `.venv\Scripts\python -m tools.backup_test create` (or `start`, `remove`), see the [exercise](external_disk_exercise.md) |
| Restart and crash check | `.venv\Scripts\python -m tools.verify_persistence` |
| Infrastructure benchmark | `.venv\Scripts\python -m tests.performance.infrastructure_benchmark` |
| Ingestion benchmark | `.venv\Scripts\python -m tests.performance.ingestion_benchmark load 10000` (or `bronze`, `recovery`, `import`) |
| Backup benchmark | `.venv\Scripts\python -m tests.performance.backup_benchmark create 10000` (or `dump`, `files`, `drill`) |
| Init process experiment (E-020), drill project only | `.venv\Scripts\python -m tests.performance.init_experiment` |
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
