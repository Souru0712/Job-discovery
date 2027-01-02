# Progress ledger

## Status on 2026-12-29: external disk exercise prepared and corrected. Next: you carry it out with your own keys

| Phase | State |
|---|---|
| 0–1 Design | Approved on 2026-12-26 with eight decisions |
| 2 Infrastructure | Approved on 2026-12-26, commit `cb9f6f6` |
| 3a Local ingestion | Approved on 2026-12-27, commit `66343cd` |
| Backup and restore (O1) | [Architecture](decisions/ADR-016-backup-and-restore.md) and [implementation](backup_design.md) approved on 2026-12-27, **for synthetic data only**, commit `b1626ef`. Recovery from an external disk is not shown, so O1 is open. The [exercise](external_disk_exercise.md) for it is prepared |
| 3b External sources | Not started. Needs a review of design and permissions first |
| 4 and later | Not started |

## Outstanding requirements

| ID | Requirement | Must be done before | State |
|---|---|---|---|
| O1 | Backup and restore of PostgreSQL and Bronze: encrypted, on an external disk, and proven by a restore | Any real application data is entered | **Open**, see below. The computer went off unexpectedly twice within a week (E-015) |
| O2 | After a restart of the computer the database is available again without help, with its data | Scheduled runs (Phase 6) | **Open**, see below |
| O3 | The origin of a backup can be proven | A real backup is trusted | **Open.** Signed backups are designed ([ADR-017](decisions/ADR-017-backup-authenticity.md), revision 2) and the design was approved on 2026-12-29. **Not built**, and nothing of its validation is done |
| O4 | The protection of decrypted and stored personal data on this computer is reviewed | Any real personal data is entered or restored | **Open.** Places, protection and four questions with the answers of the review are [listed](backup_design.md#decrypted-data-in-a-drill). Missing: your BitLocker check, the place of its recovery key, a test of a drill in memory only, and your decision about the remaining risks. The main database is affected too |
| O5 | The main container survives the end of a foreign process | Scheduled runs (Phase 6); recommended now | **Open.** Reproduced in the drill, and prevented there by `init: true` (E-020). `compose.yaml` is unchanged, because that needs your approval and a restart of the container |
| O6 | A restored database can be made the current one, in a reviewed way | **Not decided.** Recommended: before the first real application data, because until then no tested way back exists after a loss | **Open.** Not designed. Until 2026-12-27 this was part of O1; you separated it, because it needs its own design and approval |

O1 closes when all four [conditions](decisions/ADR-016-backup-and-restore.md#conditions-for-closing-o1) are met:

| Condition | State |
|---|---|
| 1. Failure tests of backup and restore pass | Met with synthetic data (E-018) |
| 2. Both real keys, fetched from where they are kept, open a real backup, also with the official `age` program | **Not met.** Needs your keys. Shown with throwaway keys |
| 3. A backup on an external disk, verified after reconnecting it | **Not met.** Needs your disk |
| 4. A complete restore from that disk, with the time measured | **Not met.** What was shown is a restore from the internal disk, 3 minutes with 10,000 synthetic jobs (E-019). It says nothing about an external disk |

O2 has two parts, and evidence for one says nothing about the other:

| Part | State |
|---|---|
| Data: PostgreSQL recovers after an unclean shutdown | Shown for a killed server, also during a load. Seen once after a real unclean shutdown, with an idle database. Still useful: a planned restart with data to compare |
| Availability: Docker and the container start by themselves | **Not met.** Docker Desktop is set not to start at sign-in, and on 2026-12-26 a person had to start it. Needs the setting switched on by the user, then a restart in which it is observed ([runbook](runbook.md#after-a-restart-of-the-computer)) |

**Built for backup and restore**

| Area | What exists |
|---|---|
| Create | `engine backup create`: one moment for database, Bronze, Git history and private configuration; encrypted while it is written; read again afterwards |
| Check and copy | `engine backup verify`, `copy`, `list` with four separate states, `keys create`, `keys check` |
| Restore | `python -m tools.restore_drill`: only into the isolated Docker project `automation-engine-drill`, with a comparison of every table, rule and file |

**Built for uploading:** a check before every push to GitHub ([runbook](runbook.md#push-to-github), E-027). Results of the user's own exercises stay in `local/`, outside of Git.

**Built for the external disk exercise:** a separate server with a database of invented records, its own passwords and folders, and `python -m tools.backup_test` to run every command against it ([description](external_disk_exercise.md#the-synthetic-system)).

**Built in Phase 3a**

| Area | What exists |
|---|---|
| Bronze | One Parquet file per batch, flushed and renamed when complete, with its own hash in the name |
| Recovery | `engine batch recover`, also before every import; `verify`, `list`, `abandon`. One run at a time |
| Permission | `engine source add`, `assess`, `history`, `enable`, `disable`, `list` |
| CSV import | `engine import csv`: strict reading, all reasons for a rejected row, history of changes |
| Run ledger | Runs, stages, attempts and row counts in `pipeline_runs` and `pipeline_tasks` |
| Schema | Migration 0003, applied to the project's database |

**Built in Phase 2:** environment and lock file, PostgreSQL in Docker, four logins, migrations 0001 and 0002, validated configuration, connections per role, logging with private values removed.

**Designed or prepared, but not working yet**

| Item | What is missing | Phase |
|---|---|---|
| Greenhouse, Lever, Ashby | No connector. They can be registered and assessed, and `source enable` refuses them | 3b |
| Making a restored database the current one | Not built. After a real loss, no tested way back exists yet (O6) | Own design and approval |
| Regular backups and a warning when they are missing | Not built. The approved design named a warning at every import; it is not useful before a real backup folder exists | With the schedule (6), or earlier if you want |
| Resume files in a backup | Not included; the database stores only their paths | Before 5 |
| Closing and reopening of jobs | Not built. A CSV file is never complete, so it would close nothing | 3b |
| Recognizing the same job in two sources | Not built. Until then each advert has its own job | 3b |
| Limit of 20% rejected records per batch | Not built. A CSV import reports every rejected row instead | 3b |
| Rebuilding history after a parser change | The tables allow it. No command does it | 3b |
| Preferences, profile and scoring files | They are read and validated. Nothing stores them in PostgreSQL or scores with them | 4 |
| `pipeline_metrics`, `data_quality_results` | Nothing writes to them | 7 |

**Test results, 2026-12-27, in Docker**
- Added until 2027-01-01: 28 unit tests of the check before a push, so 494 in total. The 168 unit tests, lint, format and type checks passed on that day. Docker was not running, so the other 326 were not repeated; they last passed on 2026-12-29, and nothing they test was changed.
- 466 tests pass: 140 unit, 295 integration, 31 failure injection. Eight more run only in the complete sweep below. Lint, format and type checks pass. In one piece, `python -m tools.run_checks` took 241 and 327 s with 454 tests (E-018), and 837 and 436 s with 466 tests on battery (E-025). One run on 2026-12-29 failed on a slow computer; the runs before and after it passed with the same code (E-025).
- Every step interrupted: 832 of 832 cases for the backup and 655 of 655 for imports kept all rules, again after the last change to the drill (E-025), and so did 20 kills at random moments (E-012, E-018).
- 63 safety rules broken on purpose, 38 of them for the backup: all caught, unchanged copies passed (E-018, E-023, E-025).
- The external disk exercise was rehearsed with throwaway keys and a second folder on the internal disk (E-022), and the steps with typed keys again after their correction (E-026). That is no evidence for O1, and says nothing about the user's own password manager, paper copy or external disk.
- PostgreSQL killed while loading 50,000 records: completed from Bronze (E-015).

**Known issues**
- **No real backup exists** (O1). The database lives in one Docker volume and the Bronze files in one folder, both on one disk.
- The documents in Git describe open gaps in the protection of the computer (O3, O4), also in old versions. The repository is public by your decision (E-028), so anyone can read them. They contain no password, key or application data.
- A backup could be forged by anyone who can write to its disk, and nothing would notice (O3).
- The main container has no init process (O5). Until then: never run several processes in one `docker exec` there. The project itself starts only single ones, which did no harm in the test (E-020).
- Two old swap files of Docker's Linux system from before the last start of the computer are in `%TEMP%`. They may contain parts of its memory (O4). They were not touched.
- **One drill failed because a connection took more than 5 s, and the root cause is not proven** (E-025). Load is the likely explanation: connections got slower under load, but none of those measured took more than 3.9 s. Battery operation, the power mode "High efficiency" and little free memory are potential contributing factors, seen later and not during the failure. On 2026-12-29 a direct connection to the main server timed out too, in one of three runs of all tests, while the whole computer was slow for an unknown reason. The drill now allows 30 s, which makes the failure less likely and does not explain it.
- One locked package, `dbt-core-experimental-parser`, exists only as source, so installing it runs its build code (E-019).
- No source is registered, and nothing was imported into the project's database. Importing needs your own permission assessment for `csv:manual`.
- A batch is held in memory: 318 MB at 10,000 synthetic records. Larger imports are estimated only, and real adverts are longer (E-013).
- A test or benchmark that is killed leaves its `engine_temp_*` databases behind ([runbook](runbook.md#tests)).
- `requirements.lock` is for Python 3.12 on Windows only.
- Server settings are PostgreSQL's defaults. Tuning waits for real workloads in Phase 7.
- Docker Desktop fails when started from inside the Claude desktop app (E-005).

**Next step:** you carry out the [external disk exercise](external_disk_exercise.md) with your own keys, only with the laptop plugged in and after its first step, the BitLocker check, has passed. Its result also answers the first question of O4; the others remain. The exercise uses the synthetic system, which exists and is filled. Real application data stays out until O1, O3 and O4 are closed. Activation (O6), automatic backups and external sources (3b) are not started.

## Environment

| Item | Finding |
|---|---|
| Folder | Empty at the start; nothing was overwritten |
| Hardware | Ryzen 7 5825U, 8 cores, 13.8 GB RAM, 284 GB free on SSD |
| System | Windows 11 Home, WSL 2.6.3 with Ubuntu |
| Python | 3.12.10 (proposed), 3.11 and 3.14 also installed |
| Docker | Desktop 4.91.0, engine 29.8.0, Compose 5.5.1. Shared with other projects |
| Git | 2.54.0; the folder was not a repository |
| Missing | psql, uv, make, GitHub CLI. None is required |
