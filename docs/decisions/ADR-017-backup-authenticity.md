# ADR-017: Signed backups, checked before anything is decrypted

Status: **design approved, revision 2, not built** · 2026-12-29 · Requirements: N7, O3

Reviewed on 2026-12-27: four of the five [decisions](../external_disk_exercise.md#decide-first) as proposed, the storage of the signing key [changed](#changes-from-revision-1). All five were approved by the user on 2026-12-29. This approves the design; O3 stays open until it is built and the [validation](#validation) has passed.

Until this is built and tested, a backup shows that it is undamaged, but not who made it. Real backups are therefore not trusted yet: O3 stays open.

## Problem
Encrypting needs only the public keys, and `backup-folder.json` shows them to everyone. Whoever can write to a backup folder can therefore invent a complete backup: dump, manifest, hashes and all. `verify` and the restore drill would accept it, because the invented parts fit together. The encryption keeps a backup secret; it says nothing about its origin.

A forged backup could contain false data, or SQL that runs during the restore. The drill limits the second, because it runs in an isolated container and starts restored code only if this project knows the commit. On a new computer nothing is known, so this last check cannot help there.

## Requirements
- Before anything is decrypted or restored, it is certain that the holder of the signing key signed exactly these files.
- The check works on an empty computer, and without this project.
- Creating a backup still needs no secret.
- Losing the signing key never makes a backup unreadable.
- Nothing in the backup folder can decide which signer is right. **A signature proves the origin only to someone who already trusts the public signing key.**
- Losing one storage medium does not end the ability to sign.

## Alternatives

| Option | Advantages | Disadvantages |
|---|---|---|
| **SSH signature, made by `ssh-keygen`** | Windows and Git for Windows contain the program. Documented format, separate file, key protected by a passphrase that our code never sees. Names the purpose of a signature. Hardware keys use the same format | An external program must be started and its exit code checked |
| minisign | Small and made for files | One more program to install and trust |
| Ed25519 with the `cryptography` package | No external program; the package is already installed, for Prefect | We would have to invent the file format and handle the passphrase |
| Shared secret (HMAC) | Simple | Whoever can check can also forge |
| Lock the disk away, sign nothing | Nothing to build | Works until the disk is lent, lost or connected to a foreign computer |

## Decision

### What is signed
The exact bytes of `backup.json`. This index is readable without a key and lists the SHA-256 of every stored file: encrypted manifest, dump, Git history, configuration and each Bronze file. One small signature therefore covers the whole backup, and the encrypted manifest with it.

| Part | Choice |
|---|---|
| Format | SSH signature (`ssh-keygen -Y sign`), Ed25519 |
| Purpose written into it | `backup@automation-engine`, so that a signature made for something else, such as a Git commit, is not accepted |
| Stored as | `signatures/<backup id>.sig`, next to `backups/`, because a finished backup never changes |
| New state | **Signed**, between verified and copied externally |

### Signing
`engine backup sign`, a separate command that a person runs after `create`:
1. Only in the local folder. A backup that comes back from an external disk is never signed.
2. Check all hashes again. Refuse if one is wrong.
3. Start `ssh-keygen`, which asks for the passphrase itself. Without a terminal the command refuses to start, because `ssh-keygen` would wait forever.
4. Check the new signature with the public key from the settings, then record the result.

`create` stays without a secret, so it can run on a schedule later. Such a backup is unsigned until a person signs it.

### Checking
`verify`, `copy` and the restore do this in a fixed order. Each step uses only what the one before has proven:

| # | Step | Protects against |
|---|---|---|
| 1 | Read `backup.json` once and check the signature over these bytes | A forged or changed index |
| 2 | Its backup ID must be the name of the folder | A signature moved to another backup |
| 3 | Compare every stored file with the signed hash | Exchanged files |
| 4 | Decrypt the manifest and compare its encrypted bytes with the signed hash **while reading** | An exchange between check and use. Today the manifest is opened a second time without this comparison |
| 5 | Compare the content of every part with the manifest, as today | The same, for all other parts |

A restore refuses a backup without a valid signature, before a server is started or a file is decrypted. There is no option to skip this. Tests sign with throwaway keys, as they do for encryption.

**Which signer is right** comes from outside the backup folder: from `ENGINE_BACKUP_SIGNER` in `.env`, or typed in on a new computer. A public key that lies next to the backup is ignored, because whoever forges the backup would exchange it too.

### Trust in the public key
The whole check rests on this one value, so it is fixed when the key is created and never learned from a backup:
1. You create the key pair in your own terminal and write the public key into `.env`, into the password manager and onto the printed sheet.
2. On a new computer `.env` is missing. Type the public key in from the sheet and compare it with the password manager. If they differ, trust no backup until you know why.
3. A new or second public key is added only by you, never because a check asks for it.

Whoever can change `.env` can also change who is trusted. That is someone who controls this Windows account, see [below](#what-a-signature-does-not-show).

### Signing key: storage, separation, recovery

| Key | Used for | Where | Never |
|---|---|---|---|
| Signing key, private | Signing | One file with a passphrase, on a removable stick | On the backup disk, in the project, in `.env`, in a chat; without a passphrase |
| **Recovery copy** of the signing key | Signing, if the first file is lost | The same file with the same passphrase, on a second medium in another place. Used once after it was made, to show that it works | The same as above, and not together with the passphrase or the printed recovery key |
| Passphrase | Opening either file | Password manager | Next to one of the files |
| Signing key, public | Checking | `.env`, password manager, and printed on the same sheet as the recovery key | Taken from a backup folder |
| Working and recovery key (`age`) | Decrypting | As in [ADR-016](ADR-016-backup-and-restore.md#encryption-and-keys) | Used for signing |

Signing and decryption keys are never the same and are not kept together, so that one theft does not allow both reading and forging.

**What the recovery copy is for.** Checking a signature needs only the public key, so old backups stay provable even if the private key is lost for good. What the copy saves is the change to a new key: without it, a new public key would have to replace the old one in `.env`, in the password manager and on paper, right after a loss, when a mistake is most likely. The price is a second file that can be stolen, which the passphrase limits.

**What must never be lost is the public key.** Without a trusted copy of it no signature can be checked, however many copies of the private key exist. That is why it has three places.

| Event | Consequence | Action |
|---|---|---|
| One file of the private signing key is lost | None. Signing and checking still work | Make a new copy from the other file, and use it once. If the file may have been found by someone, treat it as stolen |
| Both files, or the passphrase, are lost | No new signatures. Old ones can still be checked | Create a new key and add its public part. Keep the old public key as long as old backups are needed |
| One place of the public signing key is lost | None | Read it from another place and write it down again |
| Every trusted copy of the public signing key is lost | **The origin of old backups can no longer be shown** | If a private file and the passphrase exist, `ssh-keygen -y` returns the public key. Never take it from a backup |
| Signing key or its copy is stolen, and the passphrase may be known | **All** its signatures are worthless, also old ones, because a signature does not prove when it was made | Remove it from the settings. Compare the backups with the running database, sign the good ones with a new key, delete the rest by hand |
| Planned change of key | None | Both public keys are accepted until no backup with the old signature is needed |

## What a signature does not show
- **That you made it, if the public key came from the wrong place.** It shows that the holder of a certain key signed. That this is your key has to be known before.
- **That a backup is the newest one.** An older genuine backup in place of the newest has a valid signature. Before a restore, the command shows ID and age, and a person compares them. A deleted backup is not noticed either.
- **That the recorded states are true.** `events/` is not signed. Only checks that were just run count.
- **That the content is right.** Whoever controls this Windows account while the passphrase is typed can have anything signed, and can also change the database itself.

## Rationale
The index already holds the hash of everything, so authenticity costs one small file and no new package. A known format and program are used, because an own signature scheme would be the weakest part of the system.

## Trade-offs
- Each backup needs a person with key and passphrase. A schedule can create backups but not trusted ones.
- Restoring an unsigned backup is impossible, also in an emergency. The [manual way](../runbook.md#open-a-backup-without-this-project) with `age` and `pg_restore` remains, at one's own risk.
- One more secret to keep in two places, a passphrase, and one more line on the printed sheet.

## Validation
**Done (E-021):** `ssh-keygen` of this computer signs and checks an index with throwaway keys, and refused five kinds of wrong input. This shows that the approach works, not that backups are protected.

**Needed before O3 closes:**
1. Refused before anything is decrypted: no signature, another key, another purpose, a signature of another backup, a changed index, an invented backup with matching hashes, a forged public key in the folder.
2. A file exchanged between check and use is noticed.
3. The failure injection and mutation checks of ADR-016 cover `sign` as well.
4. The user signs a backup with their own key, and it is checked on the external disk with the public key from the printed sheet.
5. The user signs with the recovery copy, fetched from where it is kept, and the same public key accepts it.

## Reconsider when
Backups must be signed without a person, which needs a key in hardware or on another machine; or `age` itself can prove the sender.

## In an interview
"Encryption with a public key answers who can read a backup, not who wrote it. I sign the index that holds every hash, and check it before the first byte is decrypted. The check is only as good as the public key it starts from, so that key never comes from the backup itself."

## Changes from revision 1

| Point | Revision 1 | Now | Reason |
|---|---|---|---|
| Copy of the signing key | None. A lost key is replaced | A protected recovery copy in another place, tested once | Review of 2026-12-27: no key without a way to recover it |
| Reason for the copy | | Keeping the same signer after a loss. Not needed for checking old backups, which takes only the public key | Clarified while revising |
| Trust in the public key | One paragraph | An own section and a requirement | Review of 2026-12-27: a signature means nothing without a public key that is trusted before |
