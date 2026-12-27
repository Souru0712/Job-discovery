"""The backup folder: names that only refer to complete files, records that notice damage, one writer at a time."""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from automation_engine.core.errors import EngineError
from automation_engine.storage import backup_folder
from automation_engine.storage.backup_folder import BackupFolder, DamagedBackupError
from automation_engine.workflows.backup.manifest import BronzeEntry, bronze_target
from tests.backup_sample import file_contents, new_folder, readable_files

ID = "20261227T120000Z-0123abcd"


@pytest.fixture
def folder(tmp_path) -> BackupFolder:
    return new_folder(tmp_path / "backups")[0]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def add_backup(folder: BackupFolder, backup_id: str = ID) -> None:
    with folder.new_backup(backup_id) as draft:
        draft.add("database.dump", io.BytesIO(b"Zaphod dump"))
        draft.files.append(folder.add_shared_file(io.BytesIO(b"Zaphod batch"), sha(b"Zaphod batch")))


def test_backup_appears_only_when_it_is_complete_and_nothing_is_readable(folder):
    with pytest.raises(RuntimeError), folder.new_backup(ID) as draft:
        draft.add("database.dump", io.BytesIO(b"Zaphod"))
        assert folder.backups() == []
        raise RuntimeError
    assert folder.backups() == [] and not list((folder.root / "backups").iterdir())
    add_backup(folder)
    assert folder.backups() == [ID] and len(folder.index(ID)) == 2
    assert readable_files(folder.root) == []


def test_briefly_locked_folder_gets_its_name_after_a_moment(folder, monkeypatch):
    original, refusals = Path.rename, iter([True, True])

    def rename(path, target):
        if path.is_dir() and next(refusals, False):
            raise PermissionError(13, "Access is denied")
        return original(path, target)

    monkeypatch.setattr(Path, "rename", rename)
    monkeypatch.setattr(backup_folder.time, "sleep", lambda seconds: None)
    add_backup(folder)
    assert folder.backups() == [ID]
    monkeypatch.setattr(Path, "rename", lambda path, target: rename(path, target) if not path.is_dir() else (_ for _ in ()).throw(PermissionError(13, "Access is denied")))
    with pytest.raises(PermissionError):
        add_backup(folder, ID.replace("abcd", "abce"))
    assert folder.backups() == [ID]


def test_only_an_empty_folder_with_valid_keys_can_be_prepared(tmp_path, folder):
    with pytest.raises(EngineError, match="not empty"):
        BackupFolder.initialize(folder.root, "local", folder.public_keys)
    for keys in ([], [folder.public_keys[0]] * 2, ["age1wrong"]):
        with pytest.raises(EngineError):
            BackupFolder.initialize(tmp_path / "other", "local", keys)
    assert not (tmp_path / "other").exists()
    with pytest.raises(EngineError, match="not a backup folder"):
        BackupFolder(tmp_path)


@pytest.mark.parametrize("name", ["backup-folder.json", f"backups/{ID}/backup.json"])
def test_changed_record_is_noticed_without_a_key(folder, name):
    add_backup(folder)
    path = folder.root / name
    original = path.read_bytes()
    record = json.loads(original)
    for change in (original[:-20], original.replace(b"1", b"2", 1), json.dumps(record | {"more": 1}).encode(), b"[]", b""):
        path.write_bytes(change)
        with pytest.raises(DamagedBackupError, match="damaged"):
            BackupFolder(folder.root).index(ID)


def test_record_of_a_newer_version_is_refused(folder, monkeypatch):
    monkeypatch.setattr(backup_folder, "FORMAT", 2)
    add_backup(folder)
    monkeypatch.undo()
    with pytest.raises(EngineError, match="format 2"):
        folder.index(ID)


@pytest.mark.parametrize("name", ["../../outside.age", "/etc/passwd", "C:/Windows/x", "bronze/../../x.age", "configuration/other.yaml.age", "backup.json"])
def test_index_cannot_name_a_file_outside(folder, name):
    with folder.new_backup(ID) as draft:
        draft.files.append(backup_folder.StoredFile(name, 1, "0" * 64))
    with pytest.raises(DamagedBackupError, match="not valid"):
        folder.index(ID)
    with pytest.raises(EngineError, match="not a backup id"):
        folder.index("../x")


@pytest.mark.parametrize("path", ["bronze/../../../outside.parquet", "../bronze/x.parquet", "bronze/source_type=csv/dt=2026-01-01/../../../../x.parquet",
                                  "bronze/source_type=csv/dt=2026-01-01/x.parquet:stream", "bronze/source_type=csv/dt=2026-01-01/x.exe", "C:/x.parquet"])
def test_forged_manifest_cannot_write_elsewhere(tmp_path, path):
    with pytest.raises(DamagedBackupError, match="outside"):
        bronze_target(tmp_path, BronzeEntry(path=path, sha256="0" * 64, stored_as="x", is_referenced=True))
    good = "bronze/source_type=csv/dt=2026-01-01/manual__x.parquet"
    assert bronze_target(tmp_path, BronzeEntry(path=good, sha256="0" * 64, stored_as="x", is_referenced=True)) == tmp_path / good


def test_shared_file_needs_the_expected_content_and_damage_leads_to_a_new_one(folder):
    assert folder.add_shared_file(io.BytesIO(b"wrong"), sha(b"right")) is None
    assert not list((folder.root / "bronze").rglob("*.*"))
    first = folder.add_shared_file(io.BytesIO(b"right"), sha(b"right"))
    names = folder.shared_files()[sha(b"right")]
    assert names == [first.name] and folder.intact_shared_file(names) == first
    path = folder.root / first.name
    path.write_bytes(path.read_bytes()[:-1])
    assert folder.intact_shared_file(names) is None
    second = folder.add_shared_file(io.BytesIO(b"right"), sha(b"right"))
    assert second.name != first.name and folder.intact_shared_file(folder.shared_files()[sha(b"right")]) == second


def test_leftovers_are_removed_and_complete_backups_stay(folder):
    add_backup(folder)
    folder.record(ID, "verified", True)
    before = file_contents(folder.root)
    (folder.root / "backups" / f"{ID}.partial" / "configuration").mkdir(parents=True)
    (folder.root / "backups" / f"{ID}.partial" / "database.dump.age").write_bytes(b"half")
    (folder.root / "bronze" / "x.tmp").write_bytes(b"half")
    (folder.root / "events" / ID / "x.json.tmp").write_bytes(b"half")
    with folder.lock():
        assert file_contents(folder.root) == before
    assert file_contents(folder.root) == before


def test_results_are_added_and_kept_in_order(folder):
    folder.record(ID, "verified", True)
    folder.record(ID, "verified", False, problems=["x"])
    assert [(e.check, e.passed) for e in folder.events(ID)] == [("verified", True), ("verified", False)]


@pytest.mark.parametrize("step", [0, -3600], ids=["same moment", "clock set back"])
def test_newest_result_is_last_whatever_the_clock_says(folder, monkeypatch, step):
    class Clock(datetime):
        seconds = 0

        @classmethod
        def now(cls, tz=None):
            cls.seconds += step
            return datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=cls.seconds)

    monkeypatch.setattr(backup_folder, "datetime", Clock)
    for number in range(12):  # with one time for all, a random part of the name would decide
        folder.record(ID, "verified", number % 2 == 0, number=number)
    assert [e.details["number"] for e in folder.events(ID)] == list(range(12))


def test_one_command_at_a_time_and_a_killed_one_does_not_block(folder):
    with folder.lock(), pytest.raises(EngineError, match="Another command"), BackupFolder(folder.root).lock():
        pass
    holder = "import sys; from pathlib import Path; from automation_engine.storage.backup_folder import BackupFolder\nwith BackupFolder(Path(sys.argv[1])).lock(): print('held', flush=True); input()"
    process = subprocess.Popen([sys.executable, "-c", holder, str(folder.root)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert process.stdout.readline().strip() == b"held"
    with pytest.raises(EngineError, match="Another command"), folder.lock():
        pass
    process.kill()
    process.wait()
    for _ in range(50):  # Windows ends the interpreter shortly after its launcher
        with suppress(EngineError), folder.lock():
            return
        time.sleep(0.1)
    pytest.fail("the lock of a dead process stays")
