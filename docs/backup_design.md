# Backup and restore: implementation

Status: built, and approved for synthetic data on 2026-12-27 · Decisions and reasons are in [ADR-016](decisions/ADR-016-backup-and-restore.md), commands for daily use in the [runbook](runbook.md#backup).

## What has been shown, and what has not

Every result on this page and in E-016 to E-021 comes from **synthetic data, throwaway keys and the internal disk** of one computer. No external disk was ever connected for a test. In the tests, a folder "marked as external" is a second folder on the internal disk.

| Claim | Synthetic, internal disk | Real keys, external disk |
|---|---|---|
| A backup is created, encrypted and read again | Shown (E-018, E-019) | **Not shown** |
| Damage and interruptions are noticed | Shown (E-018) | **Not shown**, for example a disk that is unplugged while copying |
| A copy is complete and still readable after the disk was disconnected | Copy shown; disconnecting not | **Not shown** |
| The restored database and files equal the original | Shown (E-018, E-019) | **Not shown** |
| Both keys open a backup, fetched from where they are really kept | Shown for throwaway keys in files | **Not shown** |
| Recovery within 30 minutes | 3 minutes with 10,000 jobs, with preparations left out | **Not shown** |
| A backup comes from its owner | **Not shown**: nothing is signed ([ADR-017](decisions/ADR-017-backup-authenticity.md)) | **Not shown** |
| A restored database becomes the current one | Not built | Not built |

The right column is the next milestone, the [external disk exercise](external_disk_exercise.md), and O1 closes with it. The last two rows are separate requirements (O3, O6). Also open: start after a reboot (O2), protection of decrypted data (O4), and the main container (O5), all in the [progress ledger](progress_ledger.md#outstanding-requirements).

## Overview

```mermaid
flowchart TB
    subgraph PC["This computer"]
        PG[("PostgreSQL<br/>automation_engine")]
        BR["Bronze files"]
        GIT["Git history,<br/>private configuration"]
        AGE["age encryption<br/>in memory, public keys only"]
        LOC["Local backup folder"]
        CO["tools/restore_drill.py"]
    end
    subgraph EXT["External disk"]
        EF["External backup folder"]
    end
    subgraph DR["Compose project automation-engine-drill, network without an exit"]
        DDB[("automation_engine_drill")]
    end
    KEYS["Private keys: password manager, paper"]

    PG -- "pg_dump of one snapshot" --> AGE
    BR -- "new files only" --> AGE
    GIT --> AGE
    AGE --> LOC
    LOC -- "copy, check hashes" --> EF
    EF -- "read" --> CO
    KEYS -. "only for a drill or a check" .-> CO
    CO -- "docker exec, no published port" --> DDB
    PG -. "read-only, before and after" .-> CO
```

## Components

| File | Responsibility |
|---|---|
| `core/encryption.py` | Encrypt and decrypt streams with `pyrage`; read and create keys |
| `storage/backup_folder.py` | Layout, temporary names, hashes, lock, recorded results |
| `storage/database_copy.py` | `pg_dump` and `pg_restore` as streams through `docker exec` |
| `storage/fingerprint.py` | What is in a database: rows, content, rules, privileges, numbering |
| `storage/repository.py` | Git history as a stream; the search for secrets |
| `workflows/backup/` | `create`, `verify`, `copy`, `restore`, and the manifest |
| `cli/backup.py` | The `engine backup` commands |
| `tools/restore_drill.py`, `compose.drill.yaml` | The isolated drill |

No migration was needed. Results are kept in the backup folders and not in PostgreSQL, because a restored database would have forgotten them. The only new package is `pyrage` 1.4.0 (MIT), pinned by hash.

## Commands

| Command | Does | Needs a private key |
|---|---|---|
| `engine backup init <folder> --kind local\|external --public-key ... --public-key ...` | Prepares an empty folder. The keys of a folder never change | No |
| `engine backup create` | Creates a backup in `ENGINE_BACKUP_DIR`, then reads it again | No |
| `engine backup verify [--folder] [--id] [--key-file]` | Compares all hashes. With a key it also decrypts everything and compares the content | Optional |
| `engine backup copy <folder> [--id]` | Copies a backup and checks it there. Repeating it repairs damaged shared files | No |
| `engine backup list [--folder]` | The four states and the age of every backup, and the free space | No |
| `engine backup keys create --out <file>` | Creates a key pair and shows the public key | Creates one |
| `engine backup keys check [--key-file]` | Tells whether a key opens the newest backup | Yes |
| `python -m tools.restore_drill [folder] [--id] [--key-file] [--full]` | Restores into the isolated environment and compares. `--full` also installs all packages | Yes |

None of them changes the database or `data/bronze`. No command deletes a backup. `--key-file -` asks for the key without showing it.

## Backup folder

```text
<folder>/
  backup-folder.json                          id, kind, public keys
  bronze/<2 characters>/<hash>.<hash>.age     shared by all backups; the first hash is of the content, the second of the encrypted file
  backups/<backup id>/                        gets this name when it is complete, never changes afterwards
    backup.json                               stored files with sizes and hashes
    manifest.json.age                         what belongs to the backup
    database.dump.age
    repository.bundle.age                     all branches and tags; not stashes
    configuration/profile.yaml.age            and preferences.yaml.age, if they exist
  events/<backup id>/<time>-<check>-<n>.json  results of checks, only added
```

**Readable without a key:** the three kinds of JSON file. They hold ids, times, sizes, public keys, file names of this layout, hashes of encrypted files and of whole Bronze files. They hold no table names, row counts, source names or paths. The content hash of a Bronze file cannot be used to guess its content, because every file contains a random batch key. Each JSON file contains a checksum of itself, so damage is noticed without a key.

**Manifest:** backup id, database time, server version, schema revision and hash, Git commit and whether there were uncommitted changes, rows and content hash of every table, every batch with its state and file, every Bronze file with its path, hash and stored name, gaps, and size and hash of the other parts before encryption.

## Creating a backup

| # | Step | If it stops here |
|---|---|---|
| 1 | Lock the folder and remove what an interrupted command left | The operating system ends the lock |
| 2 | Search configuration and the whole Git history for the current passwords and for private keys | Nothing was written |
| 3 | Take the pipeline lock, open the snapshot (this is the moment T), list the Bronze files, release the pipeline lock | Nothing was written |
| 4 | From the snapshot: rows, hashes, rules and batches. `pg_dump` with the same snapshot, encrypted while it arrives | `<id>.partial` is not a backup; the next command removes it |
| 5 | Encrypt Bronze files that the folder does not have. The others are read and compared with their hash | Complete files are used by the next backup |
| 6 | Git history, configuration, manifest, index; each file is flushed to disk | As in 4 |
| 7 | Rename `<id>.partial` to `<id>` | The backup is **created**, but not verified. `engine backup verify` does the rest |
| 8 | Read everything again, compare hashes, record the result: **verified** | As in 7 |

Imports wait only during step 3. They can run during the rest, because Bronze files are never changed and PostgreSQL keeps the snapshot. Exit code 0 means that everything was written, was read again and has no gaps.

**Is it the right server?** The dump runs inside the container, everything else over the port. A server knows only its own snapshots, so `pg_dump` in a wrong container fails.

**A program that dies early** leaves a file that can be decrypted without an error. The exit code of `pg_dump` and `git` therefore decides, not the file.

## Comparing contents

| Compared | How |
|---|---|
| Rows | Count, and the sum of 64 bits of the MD5 of every row, per table, with fixed time zone and number formats |
| Rules | Hash over tables, columns, constraints, indexes, triggers, functions, views, comments, owners and privileges |
| Numbering | Every sequence must be beyond the highest number in its table, or the next insert would fail |
| Bronze, Git history, configuration | SHA-256 of the decrypted content |
| Batches | State, file and hash of every batch; every loaded batch has its file |

This finds accidents. It is no protection against someone who changes a backup on purpose, see [security](#security).

## Restore drill

`tools/restore_drill.py` runs on this computer and is the only part that knows both sides.

| | Main system | Drill |
|---|---|---|
| Compose project and file | `automation-engine`, `compose.yaml` | `automation-engine-drill`, `compose.drill.yaml` |
| Volume | `automation-engine_pgdata` | `automation-engine-drill_pgdata` |
| Network | Normal | `internal`, without a way out |
| Port | `127.0.0.1:5439` | None is published |
| Database | `automation_engine` | `automation_engine_drill` |
| Passwords | `.env` | Random, new for every drill, written nowhere outside the container |
| Code and data | Project folder | Temporary folder; the code is cloned from the backup |

**Why no port is published.** The design allowed one on `127.0.0.1`. Tests showed that a container on a normal network of Docker Desktop reaches every port of this computer, also those bound to `127.0.0.1`, and with them the main server (E-017). Only an `internal` network prevents it, and Docker ignores published ports there. The coordinating program therefore opens a port on `127.0.0.1` itself, for the time of the drill, and passes the bytes through `docker exec` to a small relay inside the container.

| Risk | Guard |
|---|---|
| A restore hits another server | The target must have the drill's database name, container name and a folder outside the project, and the server itself must report the name `automation-engine-drill`. There is no option to change this |
| The drill reaches the main server | The network has no way out. A test tries three addresses, with a control that succeeds from the main container |
| The drill learns a password of the main system | Programs of the drill get a cleaned environment. A test searches the container for all four passwords |
| Clean-up hits something else | Fixed project name; only `docker compose --project-name automation-engine-drill down --volumes`. Never `prune`, never by name pattern. A foreign volume and network with a similar name survive a test |
| Something else changes anyway | All other containers, volumes and networks, the start time of the main server, the content of its tables and its Bronze files are compared before and after |
| A drill is killed | The next one finds the leftovers by their label, removes them and says so. An operating system lock allows only one drill at a time |
| Code from the backup does harm | It is started only if this project knows its commit. Anyone can encrypt a file with a public key |

**Steps:** check all hashes, start the server, create the logins, decrypt the dump straight into `pg_restore` in one transaction, restore Bronze and code, compare everything, then let the restored code run `db migrate`, `db check`, `batch recover` and `batch verify`. Recovery finishes imports that were unfinished when the backup was made, as after a real restore. It runs after the comparison, so it cannot hide a difference. The result is recorded as **restored** and everything is removed, also after a failure.

## Key procedure

Carried out by the user in their own terminal. Real keys are never shown to an assistant or pasted into a chat.

1. `engine backup keys create` twice, with the output on a removable stick.
2. Working key: into the password manager, only the line that starts with `AGE-SECRET-KEY-`. Recovery key: the same line on paper, or on a separate stick that is not kept with the backup disk. Then unplug the stick of step 1.
3. `engine backup init` with both public keys, then `create`.
4. **Test:** fetch each key from where it is kept and run `engine backup keys check`. Then open one file with the official `age` program ([runbook](runbook.md#open-a-backup-without-this-project)).
5. Only then delete the key files from the stick, and make sure that none is on this computer or the backup disk. Deleting does not erase them, so keep the stick safe.
6. Repeat step 4 every six months (assumption).

The key format contains a checksum, so a typing error when entering it from paper is noticed. What happens when keys are lost is in [ADR-016](decisions/ADR-016-backup-and-restore.md#encryption-and-keys).

## Measuring RPO and RTO

Both are requirements. **Neither has been shown to be met.**

| Target | Measured as | State |
|---|---|---|
| Recovery point, 24 hours | Longest time between two backups that are created, verified and restored. Once for all folders, once counting external copies only, because only those survive the loss of the disk | No real backup exists, and nothing makes one regularly |
| Recovery time, 30 minutes | Wall time from an empty folder until all comparisons pass, including the installation of packages, from the external disk | Only parts were measured, on this computer, from its own disk and with synthetic data (E-019) |

**Not part of the measured time:** getting a computer, installing Windows, Docker and Python, downloading the image, finding the disk and the key, and making the restored database the current one, which is not built.

## Tests

| Area | What is tested |
|---|---|
| Interruption | Every step of `create`, `copy`, `verify` and `restore`: process killed, power lost before a flush, connection lost, reply lost, disk full once and permanently, `pg_dump`, `pg_restore` or `git` killed. A step is a statement, a file operation, a started program or a write into a stream |
| Damage | One byte changed, end cut off, empty, missing, for every kind of file; a file of another backup; a changed index |
| Boundary | An import and an update during a backup are not in it and do not wait for it |
| Equality | Rows in every table, with difficult text and numbers; 20 kinds of difference must each be noticed |
| Keys | Either key opens a backup, others do not; files of the official `age` program open and the reverse |
| Secrets | A password or key in configuration, in history or on another branch stops the backup and is not repeated in the message |
| Isolation | The guards in the table above |
| Drill | Twice in a row, after a killed drill, with a failed comparison, with the main server gone |
| Older schema | A backup of revision 0002 is restored and migrated |

**Must hold after every interruption**
1. What is listed as a backup is complete, and success is reported only with a record of it.
2. Earlier backups, the database and `data/bronze` are unchanged.
3. Nothing in the backup folder is readable, and no temporary file was written.
4. Repeating the command succeeds and removes what was left.

`tools.check_mutants` breaks each safety rule once and checks that a test notices. Results are in the log: E-018 for tests, E-019 for times, E-020 for the init process.

## Decrypted data in a drill

A drill must decrypt what it compares. **Until the protection below has been reviewed (O4), drills use synthetic data only, and no real personal data is entered anywhere in the system.** The main database has the same protection as the drill's volume, because both are in the same Docker disk file.

Observed on this computer on 2026-12-27:

| Place | Contains | Who can read it during a drill | Afterwards |
|---|---|---|---|
| Docker volume `automation-engine-drill_pgdata`, inside `docker_data.vhdx` (23 GB, shared with all Docker projects) | All restored rows | This Windows account, administrators, and everyone who may use Docker, without a database password | The volume is removed. Its blocks are not overwritten, so assume that they can be recovered |
| Folder `%TEMP%\automation-engine-drill-*` | Bronze files, code, Git history | This Windows account, administrators and the system. Python restricts the folder to its owner | Deleted, not overwritten. Copies in Windows restore points were not checked |
| Swap file of Docker's Linux system, `%TEMP%\<id>\swap.vhdx` | Possibly parts of its memory. It was unused when checked | The same | Two old ones from before the last start of the computer were still there, so they can outlive an unexpected shutdown |
| Page file and hibernation file of Windows | Possibly parts of memory, including a typed key | Administrators | Until overwritten |

**After a killed drill**, volume and folder stay until the next drill starts and removes them. To do it at once, see the [runbook](runbook.md#remove-decrypted-data).

**What protects these places when the computer is off:** all of them are on `C:`. Windows reports that BitLocker protection is on for `C:`. This came from the Explorer property of the drive, because `manage-bde` needs administrator rights, so it is **not confirmed yet**. It helps if the switched-off computer or its disk is stolen. It does **not** help against programs of the signed-in account, other administrators, or whoever has the BitLocker recovery key.

**To be reviewed before O4 closes**

The answers come from the review of 2026-12-27. They count as decided when you confirm them.

| # | Question | Answer of the review | Still open |
|---|---|---|---|
| 1 | Does `manage-bde -status C:`, run as administrator, show "Protection On" and 100% encrypted? | Verify it, do not assume it | A recorded [step](external_disk_exercise.md#steps) of the exercise, by you |
| 2 | Where is the BitLocker recovery key kept, and who else can reach it? | Away from the computer: password manager, and an offline copy | You check where it is today |
| 3 | Should the drill's database live only in memory (`tmpfs`)? It needs memory for the whole database and changes the approved separate volume | **Not approved** without a test | Is it practical, and does it keep rows off the disk? Linux can move `tmpfs` to its swap file, and Windows the memory of Docker to its page file, so probably not by itself. **Not tested** |
| 4 | Are page file, swap file, Docker volume and programs of the same Windows account accepted as remaining risks? | The first three only once their storage is confirmed as encrypted | Your decision after question 1. Encryption does not help against programs of the same account |

All storage of question 4 was on `C:` when checked on 2026-12-27: page file, Docker's disk file and `%TEMP%`. Deleting a file, a volume or a key is not secure erasure: the data stays until it is overwritten.

## Security

Reviewed on 2026-12-27 against the finished code. In order of weight:

| Remaining risk | Consequence | What limits it, and what you can do |
|---|---|---|
| Private keys are lost | No backup can be opened, by anyone | Two keys in two places. Test both where they are really kept |
| Someone with write access to the backup disk replaces a backup (**O3**) | A public key does not prove who made a file. A complete invented backup looks genuine | Nothing notices it today: the manifest would be invented too. The SQL of its dump would run in the isolated container; its code is started only if the commit is known here. A signature is [designed, not built](decisions/ADR-017-backup-authenticity.md). Until then, keep the disk to yourself and do not trust real backups |
| The manifest is opened a second time after its hash was checked | Someone who can write to the disk at that moment could exchange it | Part of ADR-017 |
| Restored rows are unencrypted in the drill (**O4**) | They stay on the internal disk as deleted data | See [decrypted data](#decrypted-data-in-a-drill). Not reviewed yet, so synthetic data only |
| A key file on this computer | Every program of the same Windows account can read it, and Windows does not restrict the file further | Keep it on a removable stick, or type the key |
| Other programs on this computer during a drill | They can reach the drill's port, but not log in: the passwords are random and are not in a file or in a command line | The port exists only during the drill |
| Whoever controls Docker controls everything | `docker exec` needs no database password | The same is true for the main system. On a computer with several users, limit who may use Docker |
| "External" is a statement by you | Another partition of the same disk is accepted, because only the volume can be compared | Use a disk that can be unplugged |
| A commit made while a backup runs | It was not searched for secrets | It is encrypted, and the next backup finds it |
| A secret that is no longer in `.env`, or of a kind this project does not know | It is not found in the Git history | Only current passwords and `age` keys are searched for |
| Sizes, times and the number of files are visible | They show how active the search is | Accepted |

Checked and in order: no password or key in commands, logs, error texts, records or the environment of the drill; error texts of PostgreSQL are cut before the first quoted value; names from the index and paths from the manifest cannot lead out of their folders; clean-up is limited to the label and folders of the drill.

## Limits

- Only the state at the time of a backup can be restored. What was typed afterwards is lost.
- The code of a backup is the last commit. Changes that are not committed are missing, with a warning.
- Nothing reminds you to make a backup, and none is made by itself (Phase 6).
- The drill proves a restore on this computer, not on another one.
- `verify` right after writing may read from memory instead of the disk. Verify again after reconnecting an external disk.
- Windows only: tested nowhere else.
