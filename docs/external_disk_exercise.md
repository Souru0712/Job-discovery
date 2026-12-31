# External disk exercise

Shows that an encrypted backup on an external disk can be restored, with your own keys. It uses **invented records only**, from a separate system. The real database `automation_engine` is not part of it.

**State:** prepared and rehearsed with throwaway keys on the internal disk (E-022 and E-026 in the [log](engineering_performance_and_decision_log.md)), **not carried out**. It closes O1 if every step below passes. It does not close O3 (origin of a backup), O4 (protection of decrypted data) or O6 (making a restored database the current one).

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

Neither is needed for invented records. Both are needed before a backup of real data is trusted. The answers below come from the review of 2026-12-27.

**O3, [ADR-017](decisions/ADR-017-backup-authenticity.md): signed backups. All five approved on 2026-12-29**, not built yet

| # | Decision | Approved |
|---|---|---|
| 1 | Sign with `ssh-keygen`, which Windows contains | Yes |
| 2 | A person signs, as a separate step after `create` | Yes |
| 3 | A restore refuses an unsigned backup, without a way around it | Yes |
| 4 | Signing key with a passphrase, on a stick away from the backup disk, and **a protected recovery copy** in another place. Never the same key as for encryption | Changed. Revision 1 had no copy |
| 5 | A signature does not show that a backup is the newest | Accepted and documented |

**O4, [decrypted data](backup_design.md#decrypted-data-in-a-drill). Not decided yet**

| # | Question | Answer of the review | Still open |
|---|---|---|---|
| 1 | Is `C:` encrypted, with protection on? | Check it, do not assume it | Step 1 below |
| 2 | Where is the BitLocker recovery key? | Away from this computer: in the password manager, and an offline copy | You check where yours is |
| 3 | Should the drill keep its database in memory only? | Not approved | A test whether it is practical, and whether it really keeps data off the disk |
| 4 | Are page file, swap file and Docker volume accepted as risks? | Only after step 1 shows that `C:` is encrypted. Deleting a file does not erase it | Your decision after step 1 |

## What you need

- An external disk for the backup, below `F:`. A few MB are enough.
- A **second** removable stick for the keys, below `E:`. Keys and backups must never be on the same disk.
- Your password manager, and paper for the recovery key.
- The [age program](https://github.com/FiloSottile/age/releases), for step 10.
- Docker Desktop running.
- The laptop **plugged in**, in one power mode from beginning to end, and no other heavy programs. The times are part of the result, and a drill has failed once for a reason that is not proven (E-025).
- About an hour (estimate).

Use a terminal window of Windows, from the project folder, and not the terminal panel of the Claude app, which the assistant can read. **Never paste a private key into a chat.** Private keys start with `AGE-SECRET-KEY-`; only the ones that start with `age1` are public.

## Steps

**1. Check and record the encryption of `C:`.** Open PowerShell **as administrator** for this command only:

```powershell
manage-bde -status C:
```

| Line | Needed |
|---|---|
| `Conversion Status` | `Fully Encrypted` or `Used Space Only Encrypted` |
| `Percentage Encrypted` | `100.0%` |
| `Protection Status` | `Protection On` |

Write the three values into your [local result file](#result), also if they are not as needed. **If one is not, stop here:** in the next steps your real keys pass through the memory of this computer, and Windows can write memory to its page file on `C:`. With `Used Space Only Encrypted`, everything written since then is encrypted, but remains of older deleted files may not be. That is fine here and has to be considered for O4.

This output contains no secret. The output of `manage-bde -protectors -get` does: it shows the recovery key, so never send that.

Record the power mode too:

```powershell
powercfg /getactivescheme
```

**2. Start the synthetic system.** It exists already and is filled. Expected: `start done`. If you have removed it, use `create` instead.

```powershell
.venv\Scripts\python -m tools.backup_test start
```

**3. Create two keys** on the key stick. These are your real keys, and you can keep them for real backups later.

```powershell
.venv\Scripts\engine backup keys create --out E:\working.key
```

```powershell
.venv\Scripts\engine backup keys create --out E:\recovery.key
```

Open both files with Notepad, not in a terminal, which keeps what it has shown. Then store them where they will really be kept:

| Key | Place |
|---|---|
| Working key | Password manager. **Only the line that starts with `AGE-SECRET-KEY-`**, not the whole file |
| Recovery key | The same line on paper, away from the backup disk |

If you paste the whole file later, its first line answers the question for the key, and PowerShell runs the others as commands. The key is then readable on the screen (tried with a throwaway key, E-026).

Step 4 needs the two **public** keys, which the commands have printed. **Now eject the key stick and unplug it.** It stays unplugged until step 12, so every later step can only work with the stored keys. Expected: `False`.

```powershell
Test-Path E:\
```

**4. Prepare both backup folders** with the two public keys. The name `engine-synthetic` keeps them apart from real backups later.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup init backup_test\backups --public-key <first> --public-key <second>
```

```powershell
.venv\Scripts\python -m tools.backup_test engine backup init F:\engine-synthetic --kind external --public-key <first> --public-key <second>
```

**5. Create a backup and copy it** to the external disk.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup create
```

```powershell
.venv\Scripts\python -m tools.backup_test engine backup copy F:\engine-synthetic
```

**6. Eject the disk, unplug it, connect it again.** Without this, the next step could read from memory instead of the disk. Check that it still has the same letter. The key stick stays unplugged.

**7. Verify it on the disk.** Expected: `0 problem(s)`.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup verify --folder F:\engine-synthetic
```

**8. Test both keys from where they are kept.** Run the command twice: copy the working key from the password manager, then type the recovery key from paper. It asks for the key and does not show it. Paste only after `Private key:` has appeared. Expected both times: `This key opens ...`.

If the clipboard history of Windows is on (`Win`+`V`), it may keep the key. Switch it off first, or delete the entry afterwards.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup keys check --folder F:\engine-synthetic
```

If the recovery key is refused, the paper contains a mistake. Connect the stick, correct the paper, unplug the stick again and repeat this step.

**9. Restore from the external disk, with the stored keys.** Both commands ask for the key, as in step 8. There is no key file in them on purpose: a restore with the files of step 3 would not show that you can get your keys back. Expected both times: `The backup was restored, and equals the original`.

First with the **working key from the password manager**:

```powershell
.venv\Scripts\python -m tools.backup_test drill F:\engine-synthetic
```

Then with the **recovery key from paper**. This one also installs all packages, as on an empty computer:

```powershell
.venv\Scripts\python -m tools.backup_test drill F:\engine-synthetic --full
```

`recovery_seconds` starts after the key was entered. Getting the key takes time as well in a real loss, so note roughly how long it took.

**10. Open the backup without this project**, with the `age` program and one of the stored keys. `<id>` is the name that `create` printed. If `age` is not found, write the full path of `age.exe` instead. PowerShell asks for the key, shows stars and hands it to `age`, so no key file is needed. A warning about quantum computers is normal.

```powershell
[Net.NetworkCredential]::new('', (Read-Host 'Private key' -AsSecureString)).Password | age -d -i - -o "$env:TEMP\synthetic-manifest.json" F:\engine-synthetic\backups\<id>\manifest.json.age
```

The file must contain readable text with the same `backup_id`. Then delete it:

```powershell
Remove-Item "$env:TEMP\synthetic-manifest.json"
```

**11. Show the result.** Expected: created, verified, copied externally and restored are all marked. This list and the outputs of steps 1 and 9 contain no secret, so you can send them to me.

```powershell
.venv\Scripts\python -m tools.backup_test engine backup list --folder F:\engine-synthetic
```

**12. Tidy up.** Unplug the backup disk and keep it somewhere else. Only now, when both stored keys have worked, delete `working.key` and `recovery.key` from the stick. Deleted files can be recovered from a stick, so keep it as safe as the keys themselves, and do not lend it or use it for backups.

## Result

**Your values do not belong on this page.** They describe the protection of this computer and where your keys are, and this page is uploaded with the project. Write them into `local\external_disk_exercise_result.md`. Git ignores that folder, and a backup does not contain it either.

| To record | Step |
|---|---|
| Date | |
| BitLocker on `C:`: conversion status, percentage, protection status | 1 |
| Plugged in, and power mode | 1 |
| Key stick unplugged (`Test-Path` gave `False`) | 3 |
| Where each key came from: only the kind of place, such as "password manager" | 8, 9, 10 |
| `recovery_seconds` with the working key, and with the recovery key and `--full` | 9 |
| Time to get the keys, roughly | 9 |

Here, only the outcome is noted once the exercise has been carried out: met or not met, and `recovery_seconds`. Until then nothing on this page is evidence.

| Condition of O1 | Shown by step | Result |
|---|---|---|
| Failure tests pass | Done before with synthetic data (E-018) | Met |
| Both real keys, from where they are kept, open a backup, also with `age` | 8, 9, 10 | |
| A backup on an external disk, verified after reconnecting it | 5, 6, 7 | |
| A complete restore from that disk, with the time measured | 9, `recovery_seconds` | |

## If something goes wrong

| Message or event | What it means |
|---|---|
| `is on the same drive as the data, so it is not external` | Wrong drive letter |
| `This key does not belong to this folder` | A public key was exchanged or mistyped in step 4. Prepare new folders |
| `This is not a private key of the classic kind` | A typing error, or more than the one line was pasted. The key contains a checksum, so a mistake is noticed |
| `The term 'AGE-SECRET-KEY-...' is not recognized` | The key was pasted into the command line and is now readable on the screen. Close the window and do not use this key: start again with step 3, new keys and new folders |
| The drill fails with `connection timeout expired` | This says nothing about the backup. Check that the laptop is plugged in and idle, note both, and run the step again. Tell me, also if the second run passes: the cause is not proven (E-025) |
| `was changed or damaged` in step 7 | The copy is bad, which is what the step is for. Keep the output and tell me |
| The drill fails or is interrupted | Run it again. It first removes what is left |

Messages about problems in the backup table of the [runbook](runbook.md#regularly) apply too.

## Remove the synthetic system

Deletes its server, its volume and `backup_test` with the local backups. The external disk and the real system are not touched.

```powershell
.venv\Scripts\python -m tools.backup_test remove
```
