"""The manifest: exactly what belongs to a backup. It is encrypted, because hashes of private rows can be guessed."""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, ValidationError
from pyrage.x25519 import Identity

from automation_engine.core import encryption
from automation_engine.storage.backup_folder import BackupFolder, DamagedBackupError

MANIFEST = "manifest.json.age"
_BRONZE_PATH = re.compile(r"bronze/source_type=[a-z0-9_]+/dt=\d{4}-\d{2}-\d{2}/[^/\\:]+\.parquet(\.tmp)?")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Content(_Model):
    """Size and hash before encryption."""

    size: int
    sha256: str


class BatchEntry(_Model):
    """A batch as it was at the moment of the backup."""

    batch_id: int
    batch_key: UUID
    status: str
    bronze_path: str | None
    bronze_sha256: str | None


class BronzeEntry(_Model):
    """A Bronze file and where the backup folder keeps it."""

    path: str
    sha256: str
    stored_as: str
    is_referenced: bool


class Gap(_Model):
    """A Bronze file that a batch needs, but that was intact nowhere."""

    batch_key: UUID
    path: str
    reason: str


class TableContent(_Model):
    """Rows of a table, and a hash of all of them."""

    rows: int
    content: str


class Manifest(_Model):
    """The state of all parts at one moment."""

    format: int = 1
    backup_id: str
    database_timestamp: AwareDatetime
    server_version: str
    schema_revision: str | None
    schema_sha256: str
    git_commit: str
    has_uncommitted_changes: bool
    tables: dict[str, TableContent]
    batches: list[BatchEntry]
    bronze_files: list[BronzeEntry]
    gaps: list[Gap]
    artifacts: dict[str, Content]

    def table_contents(self) -> dict[str, dict[str, Any]]:
        """Return the tables in the form of a fingerprint."""
        return {name: table.model_dump() for name, table in self.tables.items()}


def read(folder: BackupFolder, backup_id: str, key: Identity) -> Manifest:
    """Decrypt the manifest and check that it and the readable index describe the same files."""
    index = folder.index(backup_id)
    text = io.BytesIO()
    if MANIFEST not in index:
        raise DamagedBackupError(f"Backup {backup_id} has no manifest")
    with folder.path(backup_id, MANIFEST).open("rb") as file:
        encryption.decrypt(file, text, key)
    raw = json.loads(text.getvalue())
    if raw.get("format") != 1:
        raise DamagedBackupError(f"The manifest has format {raw.get('format')}, but this version reads format 1")
    try:
        manifest = Manifest.model_validate(raw)
    except ValidationError as error:
        raise DamagedBackupError(f"The manifest of {backup_id} is not valid ({error.error_count()} errors)") from None
    needed = {f"{name}.age" for name in manifest.artifacts} | {file.stored_as for file in manifest.bronze_files}
    if manifest.backup_id != backup_id or needed | {MANIFEST} != index.keys():
        raise DamagedBackupError(f"The manifest and the index of {backup_id} name different files")
    return manifest


def bronze_target(root: Path, entry: BronzeEntry) -> Path:
    """Return where a file is restored to. A forged manifest must not write anywhere else."""
    target = root / entry.path
    if not _BRONZE_PATH.fullmatch(entry.path) or not target.resolve().is_relative_to(root.resolve()):
        raise DamagedBackupError("The manifest contains a path outside of the Bronze folder")
    return target
