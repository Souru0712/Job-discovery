# ADR-016: Encrypted, verified backups of PostgreSQL and Bronze, restored next to the old data

Status: accepted, revision 4 · approved 2026-12-27 with conditions, which revision 3 included · built, and approved for synthetic data on 2026-12-27 · revision 4 only changes [when O1 closes](#changes-from-revision-3) · Requirements: N1, N4, N5, N7, O1

How it is built is in the [implementation page](../backup_design.md); what turned out differently is in the [last table](#what-changed-while-building). Making a restored database the current one is **out of scope** and needs its own review. O1 stays open until the [conditions](#conditions-for-closing-o1) are met.

## Problem
The database is in one Docker volume and the Bronze files are in one folder, both on the only disk of this computer. Applications, notes and permission assessments are typed in by hand and exist nowhere else. Raw responses cannot be fetched again, because sources show only the present. The Git repository has no remote, so the code is on this disk only as well.

## Requirements
- PostgreSQL and Bronze fit together after a restore, and the backup says exactly what belongs to it.
- A damaged or incomplete backup is never taken for a good one.
- A restore never changes the running system until a person says so.
- Backups can be encrypted, with the keys kept somewhere else.
- No password or key is ever inside a backup.
- It works on an empty computer.
- Targets, **not yet measured**: lose at most 24 hours of application data (N4), be working again within 30 minutes (N5).

## Alternatives

**Copying PostgreSQL**

| Option | Advantages | Disadvantages |
|---|---|---|
| **`pg_dump` of the one database** | Consistent while in use; restores into another server or a newer version; no superuser; contains no login passwords | Loses everything since the last backup |
| `pg_basebackup` with continuous log archiving | Loses minutes instead of a day | Copies the whole server, including password hashes and test databases; same major version only; must be watched all the time |
| Copy of the Docker volume | Simple | Only consistent when the server is stopped; also contains password hashes |

**Copying Bronze**

| Option | Advantages | Disadvantages |
|---|---|---|
| **One shared copy per backup folder, only new files are added** | Fast and small, because Bronze files never change | A file damaged in the copy is damaged for every backup in that folder. A second folder protects against this |
| Complete archive per backup | Each backup stands alone | Size grows with the number of backups times all files |

**Encryption**

| Option | Advantages | Disadvantages |
|---|---|---|
| **`age` format, through the Python package `pyrage`** | Encrypting needs only the public key, so no secret is on this computer during a backup. Several keys can open the same file. Changed or shortened files are detected. Other programs can open the files without this project | One new dependency. A private key must be kept safe |
| restic | Encryption, deduplication and clean-up are ready-made | One password both writes and reads, so it must be on this computer for every backup. The dump, the comparison and the safe restore would still have to be written |
| BitLocker on the disk | Nothing to build | Not available for external disks on Windows 11 Home. Protects the disk, not a copy of the files |
| Own format with the `cryptography` package | No new dependency | Inventing an encryption format is how mistakes are made |

## Decision

### Consistency boundary
A backup is the state of both stores at **one moment T**. While the pipeline lock is held, one read-only PostgreSQL snapshot is opened and the Bronze files are listed. Everything is derived from these two:

| Part | Belongs to the backup |
|---|---|
| PostgreSQL | Everything committed before T, and nothing after it. The dump, the row counts and the content hashes use the same snapshot |
| Bronze | Every file that a batch refers to at T. Also undamaged Bronze files that no batch refers to, marked as such, because they can hold data (ADR-011) |
| Code | The Git commit at T, with a mark if files were changed but not committed |

Bronze files are written before their rows and are never changed or deleted, so every file that T refers to already exists. The manifest records:

| Field | Content |
|---|---|
| Backup ID | For example `20261228T180000Z-3f9a2c1b` |
| Database timestamp | T, by the database clock |
| Batches | ID, key and state of every batch at T |
| Bronze files | Path, SHA-256 and stored name of every file, and whether a batch refers to it |
| Schema | Migration revision, and a hash of tables, rules, triggers and privileges |
| Content | Row count and content hash of every table |
| Code | Git commit, and whether there were uncommitted changes |

If a file is missing or damaged in Bronze but intact in the backup folder, that copy is used. If it is intact nowhere, the backup is still made, names the gap, and ends with exit code 1.

### Four separate states
None implies another. *Created* is the folder itself, which gets its final name last; a separate record could contradict it. The others are events with date and result, added and never changed.

| State | Means | Does not show |
|---|---|---|
| **Created** | Every part was written, flushed to disk and listed with its hash | That it is still readable |
| **Verified** | Every part was read again and its hash is right | That the content was right from the start |
| **Copied externally** | A complete copy is in a folder marked as external, and its hashes were checked there | That it can be used without this computer |
| **Restored** | The stored files were decrypted and restored in the isolated drill, and every table, file and rule equals the manifest | That it works on different hardware |

The third column is why all four are needed: a dump with one changed byte was restored without an error and with different content (E-016). A failed check is recorded too, and the newest result counts.

### Encryption and keys
- **Always.** There is no unencrypted backup folder. Development and tests use throwaway keys, which take one command to make.
- **While it is written.** The output of `pg_dump` goes through encryption straight into the backup folder. No unencrypted copy is ever a file.
- **Everything with content is encrypted:** dump, manifest, Bronze files, Git history, configuration. The manifest too, because a hash of a row with a salary target can be guessed. Readable without a key: backup ID, times, stored file names, sizes, and the hashes of the encrypted files and of whole Bronze files. Damage can therefore be found without the key.
- **Two key pairs.** Every backup can be opened by either. The *working key* is kept in a password manager, the *recovery key* on paper or on a separate stick. This computer stores only the two public keys.
- **Keys never enter** the project, `.env`, a backup folder, a log, a command line or a chat. Commands read them from a file or a hidden prompt, and refuse to write a new key into the project or a backup folder.
- **Key type.** X25519, the classic type of `age`. The newer post-quantum keys, which `age-keygen` makes by default since version 1.4, are not supported by `pyrage` 1.4.

| Event | Consequence and action |
|---|---|
| One key is lost | Use the other. Create a new pair and start a new folder |
| Both keys are lost | **Encrypted backups cannot be opened by anyone.** The running system is not affected; start a new folder with new keys at once |
| The backup disk is stolen | Unreadable without a key |
| A key is stolen | Whoever also has a backup can read it. New keys, new folder, delete the old folders by hand |

The password manager must be reachable without this computer. Otherwise both are lost together.

### Restore
A restore goes only into the isolated drill. The code asks the server for its name and refuses any other, so the running database cannot be a target.
1. Check the hash of every stored part, before anything is created. A damaged backup is refused.
2. Decrypt the dump straight into `pg_restore`, inside the drill's own server and one transaction.
3. Decrypt the Bronze files into the drill's own folder.
4. Compare every table, rule and file with the manifest.

Not built: a command that makes a restored database the current one. After a real loss, this step has to be done by hand until it is designed and reviewed.

### Restore drill
An isolated environment, the Compose project `automation-engine-drill`, with its own container, volume, network, database name, passwords and folder. The code comes from the Git history in the backup, not from the project folder. It never modifies or reuses the database `automation_engine`. Only the coordinating program on this computer connects to it, to read its content hashes before and after in a read-only transaction. The container receives neither its passwords nor its address. Clean-up removes only resources that carry the drill's own project label. Guards are listed in the [implementation design](../backup_design.md#restore-drill).

No port is published. A container on a normal network of Docker Desktop reaches the ports of this computer, also those bound to `127.0.0.1`, and with them the main server (E-017). The drill therefore uses a network without a way out. Docker ignores published ports there ([moby/moby#36174](https://github.com/moby/moby/issues/36174)), so the coordinating program opens a port on `127.0.0.1` for the time of the drill and passes the bytes through `docker exec`.

### Secrets are recreated, not restored

| Secret | In a backup | How it comes back |
|---|---|---|
| Passwords of the four database logins | No. A dump of one database does not contain them | `create_env` generates new ones, and `db bootstrap` applies them. Old values are not needed |
| Private encryption keys | No | Password manager, or paper |
| Access keys of sources | None exist today | To be issued again by the provider |

`.env` is never read as a file to copy. Configuration comes from a fixed list of file names, not from a search. Before anything is written, configuration and the whole Git history are searched for the current passwords and for private keys. A match stops the backup.

### Retention
Manual. No command deletes a backup, also not when the disk is full. `engine backup list` shows size and free space. To remove one, the user deletes its folder under `backups/`; the shared Bronze copy stays, because other backups need it.

## Conditions for closing O1
All of these must be proven:
1. Failure tests of backup and restore pass.
2. **Both** keys, fetched from where they are really kept, open a real backup. The official `age` program opens it too, without this project.
3. A backup is on an external disk, and was verified after the disk was disconnected and connected again.
4. A complete drill from that disk succeeded, with the recovery time measured.

Condition 1 is met with synthetic data. Restoring from an external disk has **not** been shown; the [implementation page](../backup_design.md#what-has-been-shown-and-what-has-not) keeps the two apart.

O1 shows that a backup on an external disk can be restored in isolation. It does **not** show that the system can be brought back after a loss: making a restored database the current one is a separate requirement (O6) with its own design and approval.

Two more requirements must be closed before real personal data is entered or a real backup is trusted: the origin of a backup (O3, [ADR-017](ADR-017-backup-authenticity.md)) and the protection of decrypted data (O4, [list](../backup_design.md#decrypted-data-in-a-drill)).

## Rationale
PostgreSQL's own tool does the difficult part, and the rules that Bronze already follows are enough to copy files safely. A manifest made from the same snapshot turns "the restore gave no error" into "the restore is equal". Public-key encryption removes the usual weakness of automatic backups, a password lying next to them. Restoring into a separate environment means that a test can never damage what it is supposed to protect.

## Trade-offs
- **Up to a day of typing can be lost.** Continuous archiving would reduce that to minutes, for much more operation. A backup after entering data costs seconds.
- **A new backup is not test-restored on its own.** That needs a private key, which is not on this computer. Until a drill has run, a backup is created and verified, but not proven.
- **A restore needs unencrypted storage for a short time**, listed under [Unencrypted data](#unencrypted-data).
- **Lost keys mean lost backups.** Two keys in two places reduce this risk; they do not remove it.
- **An import waits only for a moment**, while the snapshot is taken and the files are listed. During the rest it can run, and is not in the backup.
- **Docker is needed at runtime**, since `pg_dump` exists only in the container. This guarantees the right version.
- **Manual retention uses space:** at 10,000 jobs a daily dump adds about 3.7 GB a year (calculated from one dump of 10.1 MB, not measured).
- **If a source's terms require deletion** (ADR-002), its files must also be deleted from the backup folders, and backups made before then have a gap.

**Not covered:** logs; reports, which can be rebuilt; uncommitted code, with a warning; and resume files, because the database stores only their paths. The last must be solved before Phase 5 registers resumes.

## Unencrypted data
Creating, verifying and copying a backup write no unencrypted file. The drill cannot avoid it, because PostgreSQL and the program must read what they compare:

| Where | What | Removed | Limit |
|---|---|---|---|
| Volume of the drill server, inside Docker's virtual disk | All restored rows | With the volume, at the end of the drill | Deleting frees the space but does not overwrite it. The internal disk reports BitLocker protection |
| Temporary folder `automation-engine-drill-*` of the drill | Bronze files and code | At the end; after a crash by the next drill | The same. After a crash it stays until then |
| Memory of the program and of Docker | Parts of the dump while it passes through | When the program ends | Windows can write memory to its page file |
| Key file or typed key | The private key, during a drill or a check | By the user | A key on a removable stick is not copied to this computer |

Who can read these places and what protects them is on the [implementation page](../backup_design.md#decrypted-data-in-a-drill). Until that has been reviewed (O4), only synthetic data is restored.

Private configuration is only compared in memory during a drill, not written.

## Validation
Failure injection at every step of creating, copying, checking and restoring; damage to every kind of file; the drill; and a mutation check of the safety rules. Details are in the [implementation design](../backup_design.md#tests).

Recovery point and recovery time are measured as defined there. Until then they are targets. The drill runs on this computer, so it does not prove a restore on different hardware.

## Reconsider when
Losing a day is no longer acceptable, a backup takes longer than 10 minutes, or a backup folder exceeds 50 GB. The last two limits are assumptions.

## In an interview
"A backup is only a claim until it is restored. I hash the rows in the same snapshot that I dump, so a restore can be compared with the original. That matters: I found that pg_restore accepts a damaged file without an error."

## What changed while building
Found by testing, 2026-12-27:

| Approved | Built | Why |
|---|---|---|
| One published port on `127.0.0.1` | None | The drill container could reach the main server on any network that allows a published port |
| The pipeline lock is held during the dump and the copying | Only while the snapshot is taken and files are listed | The snapshot and unchangeable files are enough |
| `pyrage` reports every error | Errors are kept by our own code | It hides an error in the last write, for example on a full disk. A small backup would have looked complete |
| The drill server like the main one | With an init process | PostgreSQL restarted when a helper process of `docker exec` was killed |
| "Created" is an event | It is the final name of the folder | One source of truth |

## Changes from revision 3
Decided by the user on 2026-12-27: O1 had a fifth condition, a reviewed way to make a restored database the current one. It is now requirement O6. Proving that a backup is good and bringing a system back into operation are different things, and only the first was ever in the approved scope.

## Changes from revision 1

| Point | Revision 1 | Now |
|---|---|---|
| Encryption | None for a disk kept at home | Always, while the backup is written |
| Unencrypted dump on disk | Before encryption, in revision 2 | None when creating; only inside the drill when restoring |
| States | "Complete" and "verified", which included the test restore | Created, verified, copied externally, restored |
| Boundary | Described by the order of steps | One moment T, recorded with batches, hashes, revision and commit |
| Restore | One command including the swap | Only into the isolated drill. Making it the current database is out of scope |
| Bronze files without a batch | Not mentioned | Included and marked |
| Recovery targets | Listed as requirements | Marked as unmeasured, with a definition of how to measure them |
