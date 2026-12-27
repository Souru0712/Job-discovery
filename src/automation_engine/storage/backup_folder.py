"""A folder that holds encrypted backups. It knows names, sizes and hashes, but cannot read any content.

A backup exists once its folder has its final name; until then it is `<id>.partial`. Bronze files never change, so all
backups of a folder share one copy, named after the hash of the content and the start of the hash of the encrypted file.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Literal
from uuid import uuid4

from automation_engine.core import encryption
from automation_engine.core.encryption import Digest
from automation_engine.core.errors import EngineError

FORMAT = 1
Kind = Literal["local", "external"]
Check = Literal["verified", "copied", "restored"]

BACKUP_ID = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")
CONFIGURATION_FILES = ("profile.yaml", "preferences.yaml")
PARTS = ("database.dump", "manifest.json", "repository.bundle", *(f"configuration/{n}" for n in CONFIGURATION_FILES))
_EVENT_NAME = re.compile(r"(\d{8}T\d{12}Z)-[a-z]+-[0-9a-f]{8}\.json")
_EVENT_TIME = "%Y%m%dT%H%M%S%fZ"
_SHARED_NAME = re.compile(r"bronze/[0-9a-f]{2}/(?P<content>[0-9a-f]{64})\.(?P<stored>[0-9a-f]{16})\.age")
_BLOCK = 1024 * 1024
_RENAME_DELAYS = (0.1, 0.3, 1, 3)  # seconds


class DamagedBackupError(EngineError):
    """A backup is incomplete, or its content is not what was written."""


@dataclass(frozen=True)
class StoredFile:
    """An encrypted file of a backup. Shared Bronze files are named from the folder, all others from the backup."""

    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Event:
    """The result of one check of one backup."""

    check: Check
    passed: bool
    at: datetime
    details: dict[str, Any]


class BackupFolder:
    """An existing backup folder."""

    def __init__(self, root: Path) -> None:
        self.root = root
        try:
            described = _read_record(root / "backup-folder.json")
        except FileNotFoundError:
            raise EngineError(f"{root} is not a backup folder. Prepare one with `engine backup init`") from None
        self.folder_id: str = described["folder_id"]
        self.kind: Kind = described["kind"]
        self.public_keys: list[str] = described["public_keys"]

    @classmethod
    def initialize(cls, root: Path, kind: Kind, public_keys: Sequence[str]) -> BackupFolder:
        """Prepare an empty folder for one set of keys, which never changes."""
        keys = [str(encryption.parse_public_key(key)) for key in public_keys]
        if len(set(keys)) != len(keys) or not keys:
            raise EngineError("Give at least one public key, and each only once")
        if root.exists() and any(root.iterdir()):
            raise EngineError(f"{root} is not empty")
        for name in ("bronze", "backups", "events"):
            (root / name).mkdir(parents=True)
        _write_record(root / "backup-folder.json", {"folder_id": uuid4().hex, "kind": kind, "public_keys": keys})
        return cls(root)

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Be the only command that writes here, after removing what an interrupted one left unfinished."""
        with exclusive(self.root / ".lock", f"Another command is using {self.root}"):
            self._remove_leftovers()
            yield

    def _remove_leftovers(self) -> None:
        for folder in (self.root / "backups").glob("*.partial"):
            shutil.rmtree(folder)
        for path in [*(self.root / "bronze").rglob("*.tmp"), *(self.root / "events").rglob("*.tmp")]:
            path.unlink()

    # --- shared Bronze files

    def shared_files(self) -> dict[str, list[str]]:
        """Return the stored names for each content hash. Their content is not checked."""
        found: dict[str, list[str]] = {}
        for folder, _, names in os.walk(self.root / "bronze"):
            for name in names:
                path = f"bronze/{Path(folder).name}/{name}"
                if match := _SHARED_NAME.fullmatch(path):
                    found.setdefault(match["content"], []).append(path)
        return found

    def intact_shared_file(self, names: Sequence[str]) -> StoredFile | None:
        """Return the first of these files that is still what its name says."""
        for name in names:
            try:
                digest = hash_file(self.root / name)
            except FileNotFoundError:
                continue
            if (match := _SHARED_NAME.fullmatch(name)) and digest.sha256.startswith(match["stored"]):
                return StoredFile(name, digest.size, digest.sha256)
        return None

    def add_shared_file(self, source: BinaryIO, sha256: str) -> StoredFile | None:
        """Encrypt a file whose content must have this hash. Return None, and keep nothing, if it has another."""
        folder = self.root / "bronze" / sha256[:2]
        folder.mkdir(exist_ok=True)
        partial = folder / f"{uuid4().hex}.tmp"
        try:
            content, stored = _write_encrypted(partial, source, self.public_keys)
            if content.sha256 != sha256:
                partial.unlink()
                return None
            name = f"bronze/{sha256[:2]}/{sha256}.{stored.sha256[:16]}.age"
            partial.rename(self.root / name)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        return StoredFile(name, stored.size, stored.sha256)

    # --- backups

    def backups(self) -> list[str]:
        """Return the ids of all complete backups, oldest first."""
        return sorted(p.name for p in (self.root / "backups").iterdir() if BACKUP_ID.fullmatch(p.name))

    def newest(self) -> str:
        """Return the id of the newest backup."""
        if not (backups := self.backups()):
            raise EngineError(f"{self.root} contains no backup")
        return backups[-1]

    def index(self, backup_id: str) -> dict[str, StoredFile]:
        """Return the files that belong to a backup, by name."""
        if not BACKUP_ID.fullmatch(backup_id):
            raise EngineError("This is not a backup id")
        try:
            record = _read_record(self.root / "backups" / backup_id / "backup.json")
        except FileNotFoundError:
            raise DamagedBackupError(f"Backup {backup_id} does not exist in {self.root}, or has no index") from None
        files = [StoredFile(**file) for file in record["files"]]
        # Names come from a file on a disk that others may have had. They must not lead out of the folder.
        if record["backup_id"] != backup_id or any(not _is_valid_name(file.name) for file in files):
            raise DamagedBackupError(f"The index of backup {backup_id} is not valid")
        return {file.name: file for file in files}

    def taken_at(self, backup_id: str) -> datetime:
        """Return the moment whose state the backup holds."""
        return datetime.strptime(backup_id[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)

    def path(self, backup_id: str, name: str) -> Path:
        """Return where a file of a backup is stored."""
        return self.root / name if name.startswith("bronze/") else self.root / "backups" / backup_id / name

    @contextmanager
    def new_backup(self, backup_id: str) -> Iterator[Draft]:
        """Collect the parts of a backup. It gets its final name only if the block ends without an error."""
        final = self.root / "backups" / backup_id
        draft = Draft(final.with_name(f"{backup_id}.partial"), self.public_keys)
        draft.folder.mkdir()
        try:
            yield draft
            files = [asdict(file) for file in draft.files]
            _write_record(draft.folder / "backup.json", {"backup_id": backup_id, "files": files})
            _rename_folder(draft.folder, final)
        except BaseException:
            shutil.rmtree(draft.folder, ignore_errors=True)  # otherwise the next command removes it
            raise

    # --- results of checks

    def record(self, backup_id: str, check: Check, passed: bool, **details: object) -> None:
        """Add the result of a check. Earlier results are kept."""
        at = datetime.now(UTC)
        folder = self.root / "events" / backup_id
        folder.mkdir(exist_ok=True)
        # The newest result counts, so it must sort last. The clock of Windows moves in steps of up to 16 ms, and it can
        # be set back.
        if earlier := [match[1] for path in folder.iterdir() if (match := _EVENT_NAME.fullmatch(path.name))]:
            newest = datetime.strptime(max(earlier), _EVENT_TIME).replace(tzinfo=UTC)
            at = max(at, newest + timedelta(microseconds=1))
        name = f"{at.strftime(_EVENT_TIME)}-{check}-{uuid4().hex[:8]}.json"
        event = {"backup_id": backup_id, "check": check, "passed": passed, "at": at.isoformat(), "details": details}
        _write_record(folder / name, event)

    def events(self, backup_id: str) -> list[Event]:
        """Return the results of all checks of a backup, oldest first."""
        records = [_read_record(path) for path in sorted((self.root / "events" / backup_id).glob("*.json"))]
        return [Event(r["check"], r["passed"], datetime.fromisoformat(r["at"]), r["details"]) for r in records]


class Draft:
    """A backup that is being written."""

    def __init__(self, folder: Path, public_keys: Sequence[str]) -> None:
        self.folder, self._public_keys = folder, public_keys
        self.files: list[StoredFile] = []

    def add(self, name: str, source: BinaryIO) -> Digest:
        """Encrypt a part into the backup and return size and hash of its content."""
        path = self.folder / f"{name}.age"
        path.parent.mkdir(exist_ok=True)
        content, stored = _write_encrypted(path, source, self._public_keys)
        self.files.append(StoredFile(f"{name}.age", stored.size, stored.sha256))
        return content


def _is_valid_name(name: str) -> bool:
    return name.removesuffix(".age") in PARTS or _SHARED_NAME.fullmatch(name) is not None


def _write_encrypted(path: Path, source: BinaryIO, public_keys: Sequence[str]) -> tuple[Digest, Digest]:
    with path.open("xb") as file:
        digests = encryption.encrypt(source, file, public_keys)
        file.flush()
        os.fsync(file.fileno())
    return digests


def hash_file(path: Path) -> Digest:
    """Read a file and return its size and hash."""
    sha256, size = hashlib.sha256(), 0
    with path.open("rb") as file:
        while block := file.read(_BLOCK):
            sha256.update(block)
            size += len(block)
    return Digest(size, sha256.hexdigest())


def copy_file(source: Path, target: Path) -> Digest:
    """Copy a file under a new name, flush it, and return what was read."""
    with source.open("rb") as read, target.open("xb") as write:
        sha256, size = hashlib.sha256(), 0
        while block := read.read(_BLOCK):
            sha256.update(block)
            size += write.write(block)
        write.flush()
        os.fsync(write.fileno())
    return Digest(size, sha256.hexdigest())


def _rename_folder(source: Path, target: Path) -> None:
    """Rename a folder. Windows refuses this while a virus scanner still has one of its new files open."""
    for delay in _RENAME_DELAYS:
        try:
            source.rename(target)
            return
        except PermissionError:
            time.sleep(delay)
    source.rename(target)


def _checksum(record: dict[str, Any]) -> str:
    content = {key: value for key, value in record.items() if key != "checksum"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def _write_record(path: Path, content: dict[str, Any]) -> None:
    """Write a small readable file with a checksum of itself, so that damage to it is noticed without a key."""
    record = {"format": FORMAT, **content}
    record["checksum"] = _checksum(record)
    partial = path.with_name(path.name + ".tmp")
    try:
        with partial.open("w", encoding="utf-8", newline="\n") as file:
            json.dump(record, file, indent=1)
            file.flush()
            os.fsync(file.fileno())
        partial.rename(path)
    except OSError:
        with suppress(OSError):  # otherwise the next command removes it
            partial.unlink(missing_ok=True)
        raise


def _read_record(path: Path) -> dict[str, Any]:
    try:
        record = json.loads(path.read_bytes())
        intact = record["checksum"] == _checksum(record)
    except (ValueError, KeyError, TypeError):
        intact = False
    if not intact:
        raise DamagedBackupError(f"{path} is damaged")
    if record["format"] != FORMAT:
        raise EngineError(f"{path} has format {record['format']}, but this version reads format {FORMAT}")
    return record  # type: ignore[no-any-return]


@contextmanager
def exclusive(path: Path, message: str) -> Iterator[None]:
    """Hold a lock file. The operating system ends the lock when the process dies."""
    with path.open("a+b") as file:
        file.seek(0)
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise EngineError(message) from None
        yield
