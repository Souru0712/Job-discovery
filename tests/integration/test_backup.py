"""Creating, checking and copying backups of a synthetic system. Restoring is tested in test_restore_drill.py."""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from automation_engine.cli import app
from automation_engine.core import encryption
from automation_engine.core.errors import EngineError
from automation_engine.core.settings import PROJECT_ROOT, get_settings
from automation_engine.storage import backup_folder, database_copy
from automation_engine.storage.backup_folder import BackupFolder, DamagedBackupError
from automation_engine.storage.database import Role, connect
from automation_engine.storage.repository import SecretFoundError
from automation_engine.workflows.backup import create as create_module
from automation_engine.workflows.backup import manifest
from automation_engine.workflows.backup.copy import copy
from automation_engine.workflows.backup.create import create
from automation_engine.workflows.backup.verify import check, verify
from automation_engine.workflows.job_search import ingest
from tests.backup_sample import (
    MARK,
    csv,
    file_contents,
    git,
    import_csv,
    make_repository,
    make_system,
    new_folder,
    readable_files,
)
from tools.schema_db import temporary_database


@pytest.fixture(scope="module")
def prepared(database_name, tmp_path_factory):
    """One synthetic system and one backup of it. Tests that change something work on copies."""
    base = tmp_path_factory.mktemp("system")
    with temporary_database(template=database_name) as name:
        settings = make_system(name, base / "system")
        source = make_repository(base / "repository")
        folder, keys = new_folder(base / "backups")
        yield settings, source, folder, keys, create(settings, folder, source)


@pytest.fixture
def system(prepared, tmp_path):
    """A copy of the synthetic system, for tests that change it."""
    settings, source, folder, keys, result = prepared
    shutil.copytree(settings.data_dir.parent, tmp_path / "system")
    shutil.copytree(source, tmp_path / "repository")
    shutil.copytree(folder.root, tmp_path / "backups")
    with temporary_database(template=settings.db_name) as name:
        base = tmp_path / "system"
        changed = settings.model_copy(update={"db_name": name, "data_dir": base / "data", "config_dir": base / "config", "log_dir": base / "logs"})
        yield changed, tmp_path / "repository", BackupFolder(tmp_path / "backups"), keys, result


# --- content and boundary ----------------------------------------------------------------

def test_backup_is_complete_encrypted_and_opens_with_either_key(prepared):
    settings, source, folder, keys, result = prepared
    assert (result.problems, result.gaps, result.bronze_files, result.has_uncommitted_changes) == ([], [], 2, False)
    assert readable_files(folder.root) == []
    for key in keys:
        assert check(folder, result.backup_id, key) == []
    found = manifest.read(folder, result.backup_id, keys[0])
    with connect(settings, Role.OWNER) as conn:
        tables = [name for (name,) in conn.execute("SELECT relname::text FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'")]
        for name in tables:
            assert found.tables[name].rows == conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0] > 0, f"{name} is empty, so the tests would not notice its loss"
        assert found.schema_revision == conn.execute("SELECT version_num FROM alembic_version").fetchone()[0]
        assert [(b.batch_id, b.status, b.bronze_path) for b in found.batches] == conn.execute("SELECT batch_id, status, bronze_path FROM ingestion_batches ORDER BY started_at").fetchall()
        assert abs((conn.execute("SELECT now()").fetchone()[0] - found.database_timestamp).total_seconds()) < 600
    assert set(found.tables) == set(tables)
    assert found.git_commit == subprocess.run(["git", "-C", source, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert {f.path for f in found.bronze_files} == {p.relative_to(settings.data_dir).as_posix() for p in settings.data_dir.rglob("*.parquet")}
    assert set(found.artifacts) == {"database.dump", "repository.bundle", "configuration/profile.yaml"}


def test_changes_during_a_backup_are_not_in_it_and_do_not_wait(system, monkeypatch, tmp_path):
    settings, source, folder, keys, _ = system
    original, seen = database_copy.dump, {}

    def import_first(*args):
        before = {p.name for p in settings.data_dir.rglob("*.parquet")}
        import_csv(settings, csv("during"), tmp_path)  # would fail after 5 seconds if the backup still held the pipeline lock
        with connect(settings, Role.OWNER) as conn:
            conn.execute("UPDATE companies SET name = 'changed during the backup'")
        seen["new"] = {p.name for p in settings.data_dir.rglob("*.parquet")} - before
        return original(*args)

    monkeypatch.setattr(database_copy, "dump", import_first)
    first = create(settings, folder, source)
    monkeypatch.undo()
    found = manifest.read(folder, first.backup_id, keys[0])
    assert len(seen["new"]) == 1 and not seen["new"] & {Path(f.path).name for f in found.bronze_files}
    assert first.problems == [] and len(found.batches) == 2

    second = create(settings, folder, source)
    after = manifest.read(folder, second.backup_id, keys[0])
    assert (second.bronze_files, second.new_bronze_files, len(after.batches)) == (3, 1, 3)
    assert {name for name in found.tables if found.tables[name] != after.tables[name]} >= {"companies", "ingestion_batches", "job_listings"}


def test_same_content_gives_the_same_fingerprint_and_no_second_copy_of_bronze(system):
    settings, source, folder, keys, before = system
    files = {name for name in file_contents(folder.root) if name.startswith("bronze/")}
    result = create(settings, folder, source)
    old, new = (manifest.read(folder, r.backup_id, keys[0]) for r in (before, result))
    assert (new.tables, new.schema_sha256, new.batches, new.bronze_files) == (old.tables, old.schema_sha256, old.batches, old.bronze_files)
    assert result.new_bronze_files == 0 and {name for name in file_contents(folder.root) if name.startswith("bronze/")} == files


def test_backup_waits_for_no_running_import(system):
    settings, source, folder, _, before = system
    with ingest.pipeline_connection(settings), pytest.raises(EngineError, match="Another import"):
        create(settings, folder, source)
    assert folder.backups() == [before.backup_id]


# --- files that are lost, damaged or unknown ------------------------------------------------

def bronze_files(settings) -> list[Path]:
    return sorted(settings.data_dir.rglob("*.parquet"))


@pytest.mark.parametrize("reason", ["missing", "damaged"])
def test_lost_file_comes_from_the_backup_folder_or_is_named(system, tmp_path, reason):
    settings, source, folder, keys, _ = system
    lost = bronze_files(settings)[0]
    lost.unlink() if reason == "missing" else lost.write_bytes(lost.read_bytes()[:-1])
    assert create(settings, folder, source).gaps == []  # the folder still has it
    empty, _ = new_folder(tmp_path / "empty")
    result = create(settings, empty, source)
    assert [(g.reason, Path(g.path).name) for g in result.gaps] == [(reason, lost.name)]
    assert result.problems == [] and result.bronze_files == 1


def test_file_without_a_batch_is_kept_if_it_is_complete(system):
    settings, source, folder, keys, _ = system
    path = bronze_files(settings)[0]
    key, content = "00000000-0000-4000-8000-000000000000", path.read_bytes()
    digest = encryption.hashlib.sha256(content).hexdigest()[:16]
    complete, partial, damaged = (path.with_name(f"manual__{key[:-1]}{n}__{digest}.parquet{end}") for n, end in ((1, ""), (2, ".tmp"), (3, "")))
    for file, data in ((complete, content), (partial, content), (damaged, content[:-1])):
        file.write_bytes(data)
    result = create(settings, folder, source)
    unknown = {Path(f.path).name for f in manifest.read(folder, result.backup_id, keys[0]).bronze_files if not f.is_referenced}
    assert unknown == {complete.name, partial.name} and result.gaps == []


def test_damaged_shared_copy_is_noticed_and_replaced_by_the_next_backup(system):
    settings, source, folder, _, before = system
    stored = next((folder.root / "bronze").rglob("*.age"))
    stored.write_bytes(stored.read_bytes()[:-1])
    assert len(verify(folder, before.backup_id)) == 1
    result = create(settings, folder, source)
    assert (result.problems, result.new_bronze_files) == ([], 1)


# --- secrets ------------------------------------------------------------------------------

@pytest.mark.parametrize("secret", ["password", "key"])
@pytest.mark.parametrize("place", ["configuration", "history", "branch"])
def test_secret_stops_the_backup_and_is_not_repeated(system, secret, place, caplog):
    settings, source, folder, _, before = system
    value = settings.db_app_password.get_secret_value() if secret == "password" else encryption.new_key_file()[1].splitlines()[-1]
    if place == "configuration":
        (settings.config_dir / "preferences.yaml").write_text(f"x: {value}\n")
    else:
        if place == "branch":
            git(source, "checkout", "--quiet", "-b", "other")
        (source / "secret.txt").write_text(f"x{value}")
        git(source, "add", "."), git(source, "commit", "-qm", "x"), git(source, "rm", "-q", "secret.txt"), git(source, "commit", "-qm", "y")
        if place == "branch":
            git(source, "checkout", "--quiet", "main")
    with pytest.raises(SecretFoundError) as error:
        create(settings, folder, source)
    assert value not in str(error.value) + caplog.text
    assert folder.backups() == [before.backup_id]


def test_no_password_is_in_any_part_of_a_backup(prepared):
    settings, _, folder, keys, result = prepared
    for name in folder.index(result.backup_id):
        content = io.BytesIO()
        with folder.path(result.backup_id, name).open("rb") as file:
            encryption.decrypt(file, content, keys[0])
        assert not [s for s in settings.secret_values() if s.encode() in content.getvalue()], name
        assert b"SCRAM-SHA-256" not in content.getvalue()


# --- failures while creating ----------------------------------------------------------------

def broken(settings, folder, source, before, match):
    files = file_contents(folder.root)
    with pytest.raises((EngineError, OSError), match=match) as error:
        create(settings, folder, source)
    assert file_contents(folder.root) == files, "a failed backup left something behind"
    assert folder.backups() == [before.backup_id]
    return error


def test_wrong_container_wrong_database_and_missing_docker_are_named(system, monkeypatch):
    settings, source, folder, _, before = system
    broken(settings.model_copy(update={"db_container": "engine-does-not-exist"}), folder, source, before, "pg_dump failed with exit code 1.*[Nn]o such container")
    original = database_copy.dump
    monkeypatch.setattr(database_copy, "dump", lambda s, snapshot: original(s, "00000099-00000099-1"))  # as if another server had exported it
    broken(settings, folder, source, before, "pg_dump failed.*snapshot")
    monkeypatch.setattr(database_copy, "dump", lambda s, snapshot: database_copy.program(["engine-no-such-program"], "pg_dump"))
    broken(settings, folder, source, before, "pg_dump could not be started")


def test_dump_that_ends_early_is_not_taken_for_a_complete_one(system, monkeypatch):
    settings, source, folder, _, before = system
    command = "pg_dump -U engine_owner -d {} -Fc | head -c 5000; exit 3"
    monkeypatch.setattr(database_copy, "dump", lambda s, snapshot: database_copy.program(["docker", "exec", s.db_container, "sh", "-c", command.format(s.db_name)], "pg_dump"))
    broken(settings, folder, source, before, "pg_dump failed with exit code 3")


@pytest.mark.parametrize("after", [0, 1, 3])
def test_full_disk_in_the_middle_of_a_file_is_reported_as_such(system, monkeypatch, after):
    settings, source, folder, _, before = system
    original, count = encryption._Counted.write, iter(range(1000))

    def write(stream, data):
        if next(count) >= after:
            stream.error = OSError(28, "No space left on device")
            raise stream.error
        return original(stream, data)

    monkeypatch.setattr(encryption._Counted, "write", write)
    broken(settings, folder, source, before, "No space left")


def damage_after(monkeypatch, module, name, folder):
    """Let a function do its work, then change one byte that it wrote, as a failing disk would."""
    original = getattr(module, name)

    def damaging(*args):
        result = original(*args)
        for path in (folder.root / "backups").rglob("database.dump.age"):
            data = path.read_bytes()
            path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        return result

    monkeypatch.setattr(module, name, damaging)


def test_new_backup_is_read_again(system, tmp_path, monkeypatch):
    settings, source, _, _, _ = system
    folder, _ = new_folder(tmp_path / "failing disk")
    damage_after(monkeypatch, backup_folder, "_rename_folder", folder)
    result = create(settings, folder, source)
    assert result.problems == ["database.dump.age was changed or damaged"]
    assert [(e.check, e.passed) for e in folder.events(result.backup_id)] == [("verified", False)]


def test_copy_is_read_again(system, tmp_path, monkeypatch):
    _, _, folder, _, result = system
    target = BackupFolder.initialize(tmp_path / "failing disk", "external", folder.public_keys)
    damage_after(monkeypatch, backup_folder, "_rename_folder", target)
    assert copy(folder, target, result.backup_id) == ["database.dump.age was changed or damaged"]
    assert [(e.check, e.passed) for e in target.events(result.backup_id)] == [("verified", False)]
    assert [(e.check, e.passed) for e in folder.events(result.backup_id)] == [("verified", True), ("copied", False)]


# --- checking and copying ---------------------------------------------------------------------

DAMAGE = {"one byte changed": lambda p: p.write_bytes(p.read_bytes()[:-9] + bytes([p.read_bytes()[-9] ^ 1]) + p.read_bytes()[-8:]),
          "end cut off": lambda p: p.write_bytes(p.read_bytes()[:-1]), "empty": lambda p: p.write_bytes(b""), "missing": lambda p: p.unlink()}
PARTS = ["database.dump.age", "manifest.json.age", "repository.bundle.age", "configuration/profile.yaml.age", "bronze", "backup.json"]


@pytest.mark.parametrize("damage", DAMAGE)
@pytest.mark.parametrize("part", PARTS)
def test_every_damage_to_every_part_is_found_without_a_key(system, tmp_path, part, damage):
    _, _, folder, _, result = system
    path = next((folder.root / "bronze").rglob("*.age")) if part == "bronze" else folder.root / "backups" / result.backup_id / part
    DAMAGE[damage](path)
    problems = verify(folder, result.backup_id)
    assert len(problems) == 1 and (path.name if part != "backup.json" else result.backup_id) in problems[0]
    assert [e.passed for e in folder.events(result.backup_id)] == [True, False]
    target = BackupFolder.initialize(tmp_path / "copy", "local", folder.public_keys)
    with pytest.raises(DamagedBackupError):
        copy(folder, target, result.backup_id)
    assert target.backups() == []


def test_file_of_another_backup_is_noticed(system):
    settings, source, folder, keys, first = system
    second = create(settings, folder, source)
    a, b = (folder.root / "backups" / r.backup_id for r in (first, second))
    shutil.copyfile(a / "database.dump.age", b / "database.dump.age")
    assert check(folder, second.backup_id) == ["database.dump.age was changed or damaged"]
    shutil.copytree(a, b, dirs_exist_ok=True)  # a complete other backup under the wrong name
    assert "not valid" in check(folder, second.backup_id)[0]


def test_key_check_finds_what_hashes_of_encrypted_files_cannot(system):
    """An index that fits its files, but not the manifest: only possible if somebody or some bug rewrote it."""
    _, _, folder, keys, result = system
    index = folder.index(result.backup_id)
    shutil.rmtree(folder.root / "backups" / result.backup_id / "configuration")
    from automation_engine.storage.backup_folder import _write_record, asdict
    path = folder.root / "backups" / result.backup_id / "backup.json"
    path.unlink()
    _write_record(path, {"backup_id": result.backup_id, "files": [asdict(f) for f in index.values() if "configuration" not in f.name]})
    assert check(folder, result.backup_id) == []
    assert "name different files" in check(folder, result.backup_id, keys[0])[0]


def test_key_check_compares_content_with_the_manifest(system, monkeypatch):
    settings, source, folder, keys, _ = system
    original = create_module._add
    monkeypatch.setattr(create_module, "_add", lambda draft, name, stream: original(draft, name, stream).model_copy(update={"sha256": "0" * 64}))
    result = create(settings, folder, source)
    assert result.problems == [], "without a key this cannot be seen"
    assert "database.dump.age has other content than the manifest says" in check(folder, result.backup_id, keys[0])


def test_wrong_key_is_refused(prepared, tmp_path):
    _, _, folder, _, result = prepared
    _, others = new_folder(tmp_path / "x")
    assert "does not open" in check(folder, result.backup_id, others[0])[0]


def test_copy_is_complete_and_repeating_it_repairs_shared_files(system, tmp_path):
    settings, source, folder, keys, first = system
    target = BackupFolder.initialize(tmp_path / "copy", "external", folder.public_keys)
    second = create(settings, folder, source)
    for result in (first, second, second):
        assert copy(folder, target, result.backup_id) == []
        assert check(target, result.backup_id, keys[1]) == []
    assert target.backups() == [first.backup_id, second.backup_id] and readable_files(target.root) == []
    originals, copies = file_contents(folder.root), file_contents(target.root)
    assert {n: d for n, d in originals.items() if n.startswith(("bronze/", "backups/"))} == {n: d for n, d in copies.items() if n.startswith(("bronze/", "backups/"))}
    event = folder.events(second.backup_id)[-1]
    assert (event.check, event.passed, event.details["kind"], event.details["to"]) == ("copied", True, "external", target.folder_id)
    shared = next((target.root / "bronze").rglob("*.age"))
    shared.write_bytes(b"damaged")
    assert verify(target, first.backup_id) and copy(folder, target, second.backup_id) == [] and verify(target, first.backup_id) == []


def test_copy_refuses_itself_other_keys_and_a_folder_in_use(system, tmp_path):
    _, _, folder, _, result = system
    with pytest.raises(EngineError, match="same backup folder"):
        copy(folder, BackupFolder(folder.root), result.backup_id)
    other, _ = new_folder(tmp_path / "other")
    with pytest.raises(EngineError, match="same public keys"):
        copy(folder, other, result.backup_id)
    target = BackupFolder.initialize(tmp_path / "copy", "local", folder.public_keys)
    with target.lock(), pytest.raises(EngineError, match="Another command"):
        copy(folder, target, result.backup_id)
    assert target.backups() == []


# --- commands ------------------------------------------------------------------------------------

@pytest.fixture
def cli(system, tmp_path, monkeypatch):
    """Run commands against the copied system."""
    settings, source, _, _, _ = system
    monkeypatch.setattr(create_module.create, "__defaults__", (source,))
    for name, value in {"DB_NAME": settings.db_name, "DATA_DIR": settings.data_dir, "CONFIG_DIR": settings.config_dir, "LOG_DIR": tmp_path / "logs", "BACKUP_DIR": tmp_path / "new"}.items():
        monkeypatch.setenv(f"ENGINE_{name}", str(value))
    get_settings.cache_clear()
    yield lambda *arguments, answer=None: CliRunner().invoke(app, ["backup", *map(str, arguments)], input=answer)
    get_settings.cache_clear()


def test_commands_from_keys_to_copy(cli, tmp_path, monkeypatch):
    publics = []
    for number in (1, 2):
        result = cli("keys", "create", "--out", tmp_path / f"key{number}")
        publics.append(re.search(r"age1[0-9a-z]+", result.stdout)[0])
        assert result.exit_code == 0 and "AGE-SECRET" not in result.output
    assert cli("keys", "create", "--out", tmp_path / "key1").exit_code == 1  # never overwritten
    options = ["--public-key", publics[0], "--public-key", publics[1]]
    assert cli("create").exit_code == 1  # not prepared yet
    assert cli("init", tmp_path / "new", *options).exit_code == 0
    assert cli("init", tmp_path / "external", *options, "--kind", "external").exit_code == 1, "the same drive is not external"
    assert not (tmp_path / "external").exists()
    result = cli("create")
    assert result.exit_code == 0 and "Not proven yet" in result.stdout, result.output
    listed = cli("list").stdout
    assert "[x] created  [x] verified  [ ] copied externally  [ ] restored" in listed

    BackupFolder.initialize(tmp_path / "local copy", "local", publics)
    assert cli("copy", tmp_path / "local copy").exit_code == 0
    assert "[ ] copied externally" in cli("list").stdout, "a copy on the same disk is not an external one"
    BackupFolder.initialize(tmp_path / "external", "external", publics)  # stands for another drive
    assert cli("copy", tmp_path / "external").exit_code == 0
    assert "[x] copied externally" in cli("list").stdout

    assert cli("verify", "--key-file", tmp_path / "key1").exit_code == 0
    assert cli("keys", "check", "--key-file", tmp_path / "key2").exit_code == 0
    private = (tmp_path / "key2").read_text().splitlines()[-1]
    typed = cli("keys", "check", answer=f"{private}\n")
    assert typed.exit_code == 0 and private not in typed.output
    cli("keys", "create", "--out", tmp_path / "key3")
    assert cli("keys", "check", "--key-file", tmp_path / "key3").exit_code == 1
    dump = next((tmp_path / "new" / "backups").rglob("database.dump.age"))
    dump.write_bytes(dump.read_bytes()[:-1])
    assert cli("verify").exit_code == 1 and "[ ] verified" in cli("list").stdout

    logs = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "logs").glob("*"))
    assert "backup created" in logs and "AGE-SECRET" not in logs and MARK not in logs


def test_private_key_is_not_written_next_to_code_or_backups(cli, prepared, tmp_path):
    folder = prepared[2]
    for place in (PROJECT_ROOT / "data" / "key", folder.root / "key", folder.root / "backups" / "key"):
        assert cli("keys", "create", "--out", place).exit_code == 1
        assert not place.exists()


def test_gap_and_uncommitted_change_are_reported(cli, system, tmp_path):
    settings, source, _, _, _ = system
    BackupFolder.initialize(tmp_path / "new", "local", [encryption.new_key_file()[0]])
    (source / "code.txt").write_text("changed")
    assert "not committed" in cli("create").stdout
    shutil.rmtree(tmp_path / "new")
    BackupFolder.initialize(tmp_path / "new", "local", [encryption.new_key_file()[0]])
    bronze_files(settings)[0].unlink()
    result = cli("create")
    assert result.exit_code == 1 and "because it is missing" in result.stdout


@pytest.mark.parametrize("message,kept", [
    ('pg_restore: error: COPY failed for table "resumes": ERROR:  invalid input syntax for type integer: "95000 "x" 1"', 'pg_restore: error: COPY failed for table "resumes": ERROR:  invalid input syntax for type integer: ...'),
    ('pg_restore: error: could not execute query: ERROR:  role "engine_app" does not exist', 'pg_restore: error: could not execute query: ERROR:  role "engine_app" does not exist'),
    ('CONTEXT:  COPY resumes, line 1: "95000"', "no message"),
])
def test_error_text_of_a_program_loses_quoted_values(message, kept):
    assert database_copy._safe_text([message.encode()]) == kept


def test_records_hold_no_content(prepared):
    _, _, folder, _, result = prepared
    index = json.loads((folder.root / "backups" / result.backup_id / "backup.json").read_text())
    assert set(index) == {"format", "backup_id", "files", "checksum"} and MARK not in json.dumps(index)
