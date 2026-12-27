"""Create a backup of PostgreSQL, Bronze, Git history and private configuration as of one moment (ADR-016)."""

from __future__ import annotations

import io
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from automation_engine.core.settings import PROJECT_ROOT, Settings
from automation_engine.storage import batches, bronze, database_copy, fingerprint, repository
from automation_engine.storage.backup_folder import CONFIGURATION_FILES, BackupFolder, Draft, StoredFile
from automation_engine.storage.batches import Batch
from automation_engine.storage.bronze import FoundFile
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.backup.manifest import BatchEntry, BronzeEntry, Content, Gap, Manifest, TableContent
from automation_engine.workflows.backup.verify import verify
from automation_engine.workflows.job_search import ingest

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CreateResult:
    """What was created, and everything that is wrong with it."""

    backup_id: str
    database_timestamp: datetime
    rows: int
    bronze_files: int
    new_bronze_files: int
    gaps: Sequence[Gap]
    problems: Sequence[str]
    has_uncommitted_changes: bool


def create(settings: Settings, folder: BackupFolder, source: Path = PROJECT_ROOT) -> CreateResult:
    """Create a backup and read it back. No unencrypted copy is written anywhere."""
    with folder.lock():
        configuration = [path for name in CONFIGURATION_FILES if (path := settings.config_dir / name).exists()]
        repository.refuse_secrets(source, configuration, settings.secret_values())
        # One transaction, which ends with the connection.
        with connect(settings, Role.OWNER) as conn:
            # The lock is needed only for this moment: with the state fixed and the files listed, an import can run
            # during the rest of the backup, because it never changes an existing file.
            with ingest.pipeline_connection(settings):
                snapshot, timestamp, server_version = database_copy.freeze(conn)
                found, _ = bronze.scan(settings.data_dir)
                commit, is_changed = repository.commit(source)
            backup_id = f"{timestamp.astimezone(UTC):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8]}"
            state = fingerprint.take(conn)
            known = batches.find_all(conn)
            with folder.new_backup(backup_id) as draft:
                artifacts = {}
                with database_copy.dump(settings, snapshot) as stream:
                    artifacts["database.dump"] = _add(draft, "database.dump", stream)
                conn.close()  # nothing below needs the database
                copied = _BronzeCopy(settings.data_dir, folder, known, found)
                with repository.bundle(source) as stream:
                    artifacts["repository.bundle"] = _add(draft, "repository.bundle", stream)
                for path in configuration:
                    with path.open("rb") as file:
                        artifacts[f"configuration/{path.name}"] = _add(draft, f"configuration/{path.name}", file)
                manifest = Manifest(
                    backup_id=backup_id,
                    database_timestamp=timestamp,
                    server_version=server_version,
                    schema_revision=state.revision,
                    schema_sha256=state.schema_sha256,
                    git_commit=commit,
                    has_uncommitted_changes=is_changed,
                    tables={name: TableContent(**table) for name, table in state.tables.items()},
                    batches=[_describe(batch) for batch in known],
                    bronze_files=copied.entries,
                    gaps=copied.gaps,
                    artifacts=artifacts,
                )
                draft.add("manifest.json", io.BytesIO(manifest.model_dump_json(indent=1).encode()))
                draft.files += copied.stored.values()
        problems = verify(folder, backup_id)
    logger.info("backup created", extra={"backup_id": backup_id, "gaps": len(copied.gaps), "problems": len(problems)})
    return CreateResult(
        backup_id=backup_id,
        database_timestamp=timestamp,
        rows=sum(table["rows"] for table in state.tables.values()),
        bronze_files=len(copied.entries),
        new_bronze_files=copied.added,
        gaps=copied.gaps,
        problems=problems,
        has_uncommitted_changes=is_changed,
    )


def _add(draft: Draft, name: str, source: BinaryIO) -> Content:
    digest = draft.add(name, source)
    return Content(size=digest.size, sha256=digest.sha256)


def _describe(batch: Batch) -> BatchEntry:
    return BatchEntry(
        batch_id=batch.batch_id,
        batch_key=batch.batch_key,
        status=batch.status,
        bronze_path=batch.bronze_path,
        bronze_sha256=batch.bronze_sha256,
    )


class _BronzeCopy:
    """Adds every file that the folder does not have yet, and names those that are needed but intact nowhere."""

    def __init__(self, root: Path, folder: BackupFolder, known: Sequence[Batch], found: Sequence[FoundFile]) -> None:
        self._root, self._folder, self._present = root, folder, folder.shared_files()
        self.entries: list[BronzeEntry] = []
        self.stored: dict[str, StoredFile] = {}
        self.gaps: list[Gap] = []
        self.added = 0

        unknown = {file.path.relative_to(root).as_posix() for file in found}
        for batch in known:
            if batch.bronze_path is None or batch.bronze_sha256 is None:
                continue
            unknown.discard(batch.bronze_path)
            is_kept = self._keep(batch.bronze_path, batch.bronze_sha256, is_referenced=True)
            if not is_kept and batch.status in ("stored", "loaded"):  # an abandoned batch is known to be lost
                reason = "damaged" if (root / batch.bronze_path).exists() else "missing"
                self.gaps.append(Gap(batch_key=batch.batch_key, path=batch.bronze_path, reason=reason))
        for path in sorted(unknown):
            # Recovery can turn such a file into a batch, so it can hold data that exists nowhere else (ADR-011).
            # A damaged one holds none, and recovery would not use it either.
            if bronze.is_intact(root / path):
                self._keep(path, bronze.file_hash(root / path), is_referenced=False)
            else:
                logger.warning("damaged file without a batch is not in the backup", extra={"file": Path(path).name})

    def _keep(self, path: str, sha256: str, *, is_referenced: bool) -> bool:
        stored = self._folder.intact_shared_file(self._present.get(sha256, []))
        if stored is None:
            try:
                with (self._root / path).open("rb") as file:
                    stored = self._folder.add_shared_file(file, sha256)
            except FileNotFoundError:
                return False
            if stored is None:
                return False
            self.added += 1
            self._present[sha256] = [stored.name]
        self.stored[stored.name] = stored
        self.entries.append(BronzeEntry(path=path, sha256=sha256, stored_as=stored.name, is_referenced=is_referenced))
        return True
