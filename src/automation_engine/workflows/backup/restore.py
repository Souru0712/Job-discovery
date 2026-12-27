"""Restore a backup into an isolated server and compare it with the manifest.

The only possible target is the restore drill (ADR-016). Making a restored database the current one is not built.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from psycopg import sql
from pyrage.x25519 import Identity

from automation_engine.core import encryption
from automation_engine.core.errors import EngineError
from automation_engine.core.settings import PROJECT_ROOT, Settings
from automation_engine.storage import batches, database_copy, fingerprint
from automation_engine.storage.backup_folder import BackupFolder, DamagedBackupError
from automation_engine.storage.bootstrap import bootstrap
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.backup import manifest as manifests
from automation_engine.workflows.backup.manifest import Manifest
from automation_engine.workflows.backup.verify import check, content_hash

logger = logging.getLogger(__name__)

DRILL_PROJECT = "automation-engine-drill"
DRILL_DATABASE = "automation_engine_drill"


class NotIsolatedError(EngineError):
    """The target is not the restore drill."""


@dataclass
class Durations:
    """Wall time of each step, in the order in which they ran."""

    seconds: dict[str, float] = field(default_factory=dict)

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        """Measure a step, also when it fails."""
        started = time.perf_counter()
        try:
            yield
        finally:
            self.seconds[name] = round(time.perf_counter() - started, 2)


def require_isolated(settings: Settings) -> None:
    """Refuse every target except the server that was started for a drill."""
    if not settings.db_name.startswith(DRILL_DATABASE) or not settings.db_container.startswith(f"{DRILL_PROJECT}-"):
        raise NotIsolatedError(f"A restore goes only into {DRILL_DATABASE} in the project {DRILL_PROJECT}")
    if settings.data_dir.resolve().is_relative_to(PROJECT_ROOT):
        raise NotIsolatedError("A restore must not write into the project folder")
    with connect(settings, Role.ADMIN, dbname="postgres") as conn:
        row = conn.execute("SELECT current_setting('cluster_name')").fetchone()
    if row != (DRILL_PROJECT,):
        raise NotIsolatedError(f"The server on port {settings.db_port} was not started for a restore drill")


def restore(settings: Settings, folder: BackupFolder, backup_id: str, key: Identity, durations: Durations) -> Manifest:
    """Restore a backup into an empty database and folder. Repeating it starts again from the beginning."""
    require_isolated(settings)
    with durations.step("check hashes"):
        if problems := check(folder, backup_id):
            raise DamagedBackupError(f"Backup {backup_id} is not restored: {'; '.join(problems)}")
        manifest = manifests.read(folder, backup_id, key)
    with durations.step("restore database"):
        with connect(settings, Role.ADMIN, dbname="postgres", autocommit=True) as conn:
            name = sql.Identifier(settings.db_name)
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
        bootstrap(settings)
        with (
            folder.path(backup_id, "database.dump.age").open("rb") as file,
            database_copy.restore(settings) as target,
        ):
            _, content = encryption.decrypt(file, target, key)
        _expect("database.dump", manifest.artifacts["database.dump"].sha256, content.sha256)
    with durations.step("restore Bronze"):
        for entry in manifest.bronze_files:
            path = manifests.bronze_target(settings.data_dir, entry)
            path.parent.mkdir(parents=True, exist_ok=True)
            with folder.path(backup_id, entry.stored_as).open("rb") as file, path.open("wb") as restored:
                _, content = encryption.decrypt(file, restored, key)
            _expect(entry.path, entry.sha256, content.sha256)
    with durations.step("check configuration"):  # in memory only, because nothing in a drill needs the files
        for part, expected in manifest.artifacts.items():
            if part.startswith("configuration/"):
                _expect(part, expected.sha256, content_hash(folder, backup_id, f"{part}.age", key))
    return manifest


def restore_repository(folder: BackupFolder, backup_id: str, key: Identity, manifest: Manifest, target: Path) -> None:
    """Decrypt the Git history into a file that `git clone` reads."""
    with folder.path(backup_id, "repository.bundle.age").open("rb") as file, target.open("wb") as restored:
        _, content = encryption.decrypt(file, restored, key)
    _expect("repository.bundle", manifest.artifacts["repository.bundle"].sha256, content.sha256)


def _expect(name: str, expected: str, found: str) -> None:
    if found != expected:
        raise DamagedBackupError(f"{name} has other content than the manifest says")


def compare(settings: Settings, manifest: Manifest) -> list[str]:
    """Compare the restored database with the original as it was at the moment of the backup."""
    with connect(settings, Role.OWNER) as conn:
        found = fingerprint.take(conn)
        known = batches.find_all(conn)
        problems = fingerprint.numbering_problems(conn)
    problems += fingerprint.differences(manifest.table_contents(), found.tables)
    if found.revision != manifest.schema_revision:
        problems.append(f"schema is at {found.revision} instead of {manifest.schema_revision}")
    if found.schema_sha256 != manifest.schema_sha256:
        problems.append("tables, rules, triggers or privileges differ from the original")
    expected = [(b.batch_id, b.batch_key, b.status, b.bronze_path, b.bronze_sha256) for b in manifest.batches]
    if [(b.batch_id, b.batch_key, b.status, b.bronze_path, b.bronze_sha256) for b in known] != expected:
        problems.append("batches differ from the manifest")
    files = {file.path: file.sha256 for file in manifest.bronze_files}
    gaps = {gap.path for gap in manifest.gaps}
    for batch in known:
        is_needed = batch.status in ("stored", "loaded") and batch.bronze_path not in gaps
        if is_needed and files.get(batch.bronze_path or "") != batch.bronze_sha256:
            problems.append(f"the Bronze file of batch {batch.batch_key} is not in the backup")
    return problems
