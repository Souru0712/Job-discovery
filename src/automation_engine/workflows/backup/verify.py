"""Read a backup again and compare every file with its hash, with or without a key."""

from __future__ import annotations

import logging
from typing import BinaryIO, cast

from pyrage.x25519 import Identity

from automation_engine.core import encryption
from automation_engine.core.errors import EngineError
from automation_engine.storage.backup_folder import BackupFolder, hash_file
from automation_engine.workflows.backup import manifest as manifests

logger = logging.getLogger(__name__)


class _Nowhere:
    """Takes decrypted content and forgets it; only its hash is of interest."""

    def write(self, data: bytes) -> int:
        return len(data)

    def flush(self) -> None:
        pass


def verify(folder: BackupFolder, backup_id: str, key: Identity | None = None) -> list[str]:
    """Check a backup, record the result, and return every problem. Only for the holder of the folder's lock."""
    problems = check(folder, backup_id, key)
    folder.record(backup_id, "verified", not problems, problems=problems, with_key=key is not None)
    for problem in problems:
        logger.error("backup is damaged", extra={"backup_id": backup_id, "problem": problem})
    return problems


def check(folder: BackupFolder, backup_id: str, key: Identity | None = None) -> list[str]:
    """Check a backup without recording anything."""
    try:
        index = folder.index(backup_id)
    except EngineError as error:
        return [str(error)]
    problems = []
    for name, expected in index.items():
        try:
            found = hash_file(folder.path(backup_id, name))
        except FileNotFoundError:
            problems.append(f"{name} is missing")
            continue
        if (found.size, found.sha256) != (expected.size, expected.sha256):
            problems.append(f"{name} was changed or damaged")
    if key and not problems:
        problems = _check_contents(folder, backup_id, key)
    return problems


def _check_contents(folder: BackupFolder, backup_id: str, key: Identity) -> list[str]:
    """Decrypt everything and compare it with the manifest."""
    try:
        manifest = manifests.read(folder, backup_id, key)
    except EngineError as error:
        return [str(error)]
    contents = {f"{name}.age": content.sha256 for name, content in manifest.artifacts.items()}
    contents |= {file.stored_as: file.sha256 for file in manifest.bronze_files}
    problems = []
    for name, sha256 in contents.items():
        try:
            found = content_hash(folder, backup_id, name, key)
        except encryption.DecryptionError as error:
            problems.append(f"{name}: {error}")
            continue
        if found != sha256:
            problems.append(f"{name} has other content than the manifest says")
    return problems


def content_hash(folder: BackupFolder, backup_id: str, name: str, key: Identity) -> str:
    """Decrypt a stored file without keeping it, and return the hash of its content."""
    with folder.path(backup_id, name).open("rb") as file:
        _, content = encryption.decrypt(file, cast(BinaryIO, _Nowhere()), key)
    return content.sha256
