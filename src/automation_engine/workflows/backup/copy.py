"""Copy a backup into a second folder and check it there. Files stay encrypted, so no key is needed."""

from __future__ import annotations

import logging
from pathlib import Path
from uuid import uuid4

from automation_engine.core.errors import EngineError
from automation_engine.storage.backup_folder import BackupFolder, DamagedBackupError, StoredFile, copy_file
from automation_engine.workflows.backup.verify import verify

logger = logging.getLogger(__name__)


def copy(source: BackupFolder, target: BackupFolder, backup_id: str) -> list[str]:
    """Copy one backup and return every problem found in the copy. Repeating it completes the copy or checks it."""
    if source.folder_id == target.folder_id:
        raise EngineError("Source and target are the same backup folder")
    if set(source.public_keys) != set(target.public_keys):
        raise EngineError("Both folders must be prepared with the same public keys")
    with source.lock(), target.lock():
        index = source.index(backup_id)
        for file in index.values():
            # Also repairs a damaged copy. A shared file can be needed by several backups.
            if file.name.startswith("bronze/") and target.intact_shared_file([file.name]) != file:
                _copy_checked(source.path(backup_id, file.name), target.path(backup_id, file.name), file)
        if backup_id not in target.backups():
            with target.new_backup(backup_id) as draft:
                for file in index.values():
                    if not file.name.startswith("bronze/"):
                        _copy_checked(source.path(backup_id, file.name), draft.folder / file.name, file)
                draft.files = list(index.values())
        problems = verify(target, backup_id)
        source.record(backup_id, "copied", not problems, to=target.folder_id, kind=target.kind, problems=problems)
    logger.info("backup copied", extra={"backup_id": backup_id, "kind": target.kind, "problems": len(problems)})
    return problems


def _copy_checked(source: Path, target: Path, expected: StoredFile) -> None:
    """Copy a file so that its name only ever refers to a complete one with the expected content."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(f"{uuid4().hex}.tmp")
    try:
        copied = copy_file(source, partial)
        if (copied.size, copied.sha256) != (expected.size, expected.sha256):
            raise DamagedBackupError(f"{expected.name} is damaged in the folder to copy from")
        partial.replace(target)
    except FileNotFoundError:
        raise DamagedBackupError(f"{expected.name} is missing in the folder to copy from") from None
    finally:
        partial.unlink(missing_ok=True)
