# External disk exercise

Shows that an encrypted backup on an external disk can be restored, with your own keys. It uses **invented records only**, from a separate system. The real database `automation_engine` is not part of it.

**State:** prepared and rehearsed with throwaway keys on the internal disk (E-022 in the [log](engineering_performance_and_decision_log.md)), **not carried out**. It closes O1 if every step below passes. It does not close O3 (origin of a backup), O4 (protection of decrypted data) or O6 (making a restored database the current one).

## The synthetic system

| | Real system | Synthetic system |
|---|---|---|
| Compose project | `automation-engine` | `automation-engine-backup-test` |
| Database, port | `automation_engine`, 5439 | `automation_engine_backup_test`, 5440 |
| Passwords | `.env` | `backup_test\passwords.json`, random |
| Bronze files | `data` | `backup_test\data` |
| Private configuration | `config\*.yaml` | `backup_test\config`, copies of the sample files |
| Local backups | `ENGINE_BACKUP_DIR` | `backup_test\backups` |

**Why a server of its own.** Logins and passwords belong to a whole PostgreSQL server. A second database on the main server would have used the same passwords, and setting new ones would have changed those of the real system.

`python -m tools.backup_test engine ...` runs any `engine` command against this system, and `... drill ...` the restore drill. Both receive every setting, so nothing is read from `.env`. Before a backup, configuration and Git history are also searched for the passwords of the real system.

**What is in it**, all of it recognizable as invented:

| Area | Content |
|---|---|
| Jobs | 750 adverts of companies called "Fictional ...", with links to `example.com`, changes in pay and text, one merged duplicate |
| Batches | Four loaded with a Bronze file each, one unchanged, one failed. Eight rejected rows |
| Permissions | Three invented sources, one of them refused. No real terms were read, because the sources do not exist |
| Evaluations | Two versions of profile, preferences and scoring, and an evaluation of each job with both. **The scores are invented**; scoring is not built yet |
| Applications | 63 with statuses, interviews, notes, a correction and second attempts |
| Everything else | At least one row in every table, and text that careless copying breaks |

## Decide first

You wanted to review these two before the exercise. Neither is needed for invented records; both are needed before a backup of real data is trusted.

**O3, [ADR-017](decisions/ADR-017-backup-authenticity.md): signed backups**

| # | Decision | Proposed | If you decide otherwise |
|---|---|---|---|
| 1 | Sign with `ssh-keygen`, which Windows contains | Yes | Another program to install, or an own format |
| 2 | A person signs, as a separate step after `create` | Yes | A signing key without protection on this computer |
| 3 | A restore refuses an unsigned backup, without a way around it | Yes | One careless option makes the signature worthless |
| 4 | One signing key with a passphrase on the key stick, no copy | Yes | A copy is one more thing to steal, and a lost key can be replaced |
| 5 | Accepted: a signature does not show that a backup is the newest | Yes | Needs a record outside the disk, not designed |

**O4, [decrypted data](backup_design.md#decrypted-data-in-a-drill)**

| # | Question | Recommendation |
|---|---|---|
| 1 | Is `C:` fully encrypted, with protection on? | Run the command below as administrator |
| 2 | Where is the BitLocker recovery key, and who can reach it? | Not only on this computer |
| 3 | Should the drill keep its database in memory only? | Decide after a test, which has not been made |
| 4 | Are other programs of your Windows account, the page file and the swap file accepted as risks? | Yes, for one person on an encrypted computer |

```powershell
manage-bde -status C:
```

## What you need

- An external disk for the backup, below `F:`. A few MB are enough.
- A **second** removable stick for the keys, below `E:`. Keys and backups must never be on the same disk.
- Your password manager, and paper or a printer for the recovery key.
- The [age program](https://github.com/FiloSottile/age/releases), for step 9.
- Docker Desktop running. About half an hour.

Run everything in your own terminal, from the project folder. **Never paste a private key into a chat.** Keys start with `AGE-SECRET-KEY-`; only the ones that start with `age1` are public.

## Steps

**1. Start the synthetic system.** It exists already and is filled. Expected: `start done`. If you have removed it, use `create` instead.

```powershell
.venv\Scripts\python -m tools.backup_test start
```

**2. Create two keys** on the key stick. These are your real keys, and you can keep them for real backups later.

```powershell
.venv\Scripts\engine backup keys create --out E:\working.key
```

```powershell
.venv\Scripts\engine backup keys create --out E:\recovery.key
```

Put the content of `working.key` into the password manager. Print `recovery.key` or write it down, and keep it away from the backup disk.

**3. Prepare both backup folders** with the two public keys. The name `engine-synthetic` keeps them apart from real backups later.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup init backup_test\backups --public-key <first> --public-key <second>
```

```powershell
.venv\Scripts\python -m tools.backup_test engine backup init F:\engine-synthetic --kind external --public-key <first> --public-key <second>
```

**4. Create a backup and copy it** to the external disk.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup create
```

```powershell
.venv\Scripts\python -m tools.backup_test engine backup copy F:\engine-synthetic
```

**5. Eject the disk, unplug it, connect it again.** Without this, the next step could read from memory instead of the disk. Check that it still has the same letter.

**6. Verify it on the disk.** Expected: `0 problem(s)`.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup verify --folder F:\engine-synthetic
```

**7. Test both keys from where they are kept**, not from the stick. Copy the working key from the password manager, and type the recovery key from paper. The command asks for the key and does not show it. Expected both times: `This key opens ...`.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup keys check --folder F:\engine-synthetic
```

**8. Restore from the external disk**, once with each key. The second time also installs all packages, as on an empty computer. Expected: `The backup was restored, and equals the original`.

```powershell
.venv\Scripts\python -m tools.backup_test drill F:\engine-synthetic --key-file E:\working.key
```

```powershell
.venv\Scripts\python -m tools.backup_test drill F:\engine-synthetic --key-file E:\recovery.key --full
```

**9. Open the backup without this project**, with the `age` program. `<id>` is the name that `create` printed.

```powershell
age -d -i E:\recovery.key -o "$env:TEMP\synthetic-manifest.json" F:\engine-synthetic\backups\<id>\manifest.json.age
```

The file must contain readable text with the same `backup_id`. Then delete it:

```powershell
Remove-Item "$env:TEMP\synthetic-manifest.json"
```

**10. Show the result.** Expected: created, verified, copied externally and restored are all marked. This list and the output of step 8 contain no secret, so you can send them to me.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup list --folder F:\engine-synthetic
```

**11. Tidy up.** Delete `working.key` and `recovery.key` from the stick if it stays at the computer. Unplug the disk and keep it somewhere else.

## Result

To be filled in when it has been carried out. Until then nothing on this page is evidence.

| Condition of O1 | Shown by step | Result |
|---|---|---|
| Failure tests pass | Done before with synthetic data (E-018) | Met |
| Both real keys, from where they are kept, open a backup, also with `age` | 7, 8, 9 | |
| A backup on an external disk, verified after reconnecting it | 4, 5, 6 | |
| A complete restore from that disk, with the time measured | 8, `recovery_seconds` | |

## If something goes wrong

| Message or event | What it means |
|---|---|
| `is on the same drive as the data, so it is not external` | Wrong drive letter |
| `This key does not belong to this folder` | A public key was exchanged or mistyped in step 3. Prepare new folders |
| `This is not a private key of the classic kind` in step 7 | A typing error. The key contains a checksum, so it is always noticed |
| `was changed or damaged` in step 6 | The copy is bad, which is what the step is for. Keep the output and tell me |
| The drill fails or is interrupted | Run it again. It first removes what is left |

Messages about problems in the backup table of the [runbook](runbook.md#regularly) apply too.

## Remove the synthetic system

Deletes its server, its volume and `backup_test` with the local backups. The external disk and the real system are not touched.

```powershell
.venv\Scripts\python -m tools.backup_test remove
```
