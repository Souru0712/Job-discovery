"""Restoring into the isolated Docker project: equality with the original, isolation from everything else, and clean-up.

These tests start and remove the Compose project automation-engine-drill. The "main" system is a temporary database with synthetic data.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import time
from contextlib import suppress

import pytest
from alembic import command
from psycopg import OperationalError
from psycopg.errors import UniqueViolation

from automation_engine.core import encryption
from automation_engine.core.errors import DatabaseUnavailableError, EngineError
from automation_engine.core.settings import PROJECT_ROOT, get_settings
from automation_engine.storage.backup_folder import DamagedBackupError
from automation_engine.storage.database import Role, check_database, connect
from automation_engine.storage.migrations import alembic_config, expected_revision, migrate
from automation_engine.workflows.backup import manifest as manifests
from automation_engine.workflows.backup.create import create
from automation_engine.workflows.backup.restore import (
    DRILL_DATABASE,
    DRILL_PROJECT,
    Durations,
    NotIsolatedError,
    compare,
    require_isolated,
    restore,
)
from automation_engine.workflows.job_search import ingest, recovery
from tests.backup_sample import csv, file_contents, import_csv, make_repository, make_system, new_folder
from tools import restore_drill
from tools.restore_drill import (
    CONTAINER,
    DrillEnvironment,
    docker,
    drill_resources,
    main_system,
    other_resources,
)
from tools.schema_db import temporary_database


@pytest.fixture(scope="module")
def backup(tmp_path_factory):
    """A synthetic main system and an encrypted backup of it."""
    base = tmp_path_factory.mktemp("main")
    with temporary_database() as name:
        settings = make_system(name, base / "system")
        folder, keys = new_folder(base / "backups")
        yield settings, folder, keys, create(settings, folder, make_repository(base / "repository")).backup_id


@pytest.fixture(scope="module")
def drill(backup):
    """One running drill environment for all tests of the restore itself."""
    before = other_resources()
    with DrillEnvironment() as environment:
        yield environment
    assert drill_resources() == [] and not environment.folder.exists()
    assert other_resources() == before, "the drill changed other Docker resources"


@pytest.fixture
def restored(backup, drill):
    """The backup, freshly restored."""
    shutil.rmtree(drill.settings.data_dir, ignore_errors=True)
    _, folder, keys, backup_id = backup
    return drill.settings, restore(drill.settings, folder, backup_id, keys[0], Durations())


# --- equality --------------------------------------------------------------------------------

def test_restored_system_equals_the_original_and_works(backup, restored, tmp_path):
    original, folder, keys, _ = backup
    settings, manifest = restored
    assert compare(settings, manifest) == []
    assert file_contents(settings.data_dir) == file_contents(original.data_dir)
    assert check_database(settings, expected_revision()).problems == []
    with connect(settings, Role.OWNER) as new, connect(original, Role.OWNER) as old:
        for table in manifest.tables:  # directly, without any hash
            query = f"SELECT t::text FROM {table} t ORDER BY 1"
            assert new.execute(query).fetchall() == old.execute(query).fetchall(), table
    with ingest.pipeline_connection(settings) as conn:
        assert recovery.verify(conn, settings.data_dir) == (2, [])
    import_csv(settings, csv("after the restore"), tmp_path)  # would fail if a number were given twice
    assert compare(settings, manifest) != []


def test_restore_can_be_repeated_with_the_other_key(backup, restored, drill):
    _, folder, keys, backup_id = backup
    manifest = restore(drill.settings, folder, backup_id, keys[1], Durations())
    assert compare(drill.settings, manifest) == []


RULES, CONTENT = "rules, triggers or privileges", "has the right number of rows, but different content"
CHANGES = {
    "one value": ("UPDATE companies SET name = name || ' ' WHERE company_id = (SELECT min(company_id) FROM companies)", f"table companies {CONTENT}"),
    "empty instead of missing": ("UPDATE source_listings SET requisition_id = '' WHERE source_listing_id = (SELECT min(source_listing_id) FROM source_listings)", f"table source_listings {CONTENT}"),
    "last digit of a number": ("UPDATE pipeline_metrics SET value = 0.10000000000000002 WHERE value = 0.1", f"table pipeline_metrics {CONTENT}"),
    "one microsecond": ("UPDATE pipeline_runs SET started_at = started_at - interval '1 microsecond' WHERE run_id = (SELECT min(run_id) FROM pipeline_runs)", f"table pipeline_runs {CONTENT}"),
    "values of two rows exchanged": ("UPDATE job_listings a SET title = b.title FROM job_listings b WHERE a.job_id <> b.job_id AND a.title <> b.title AND ARRAY[a.job_id, b.job_id] <@ (SELECT ARRAY[min(job_id), max(job_id)] FROM job_listings)", f"table job_listings {CONTENT}"),
    "one row less": ("DELETE FROM ingestion_rejects WHERE reject_id = (SELECT min(reject_id) FROM ingestion_rejects)", "table ingestion_rejects has 1 rows instead of 2"),
    "one table less": ("DROP TABLE ai_invocations", "table ai_invocations is missing"),
    "one table more": ("CREATE TABLE more (i int); ALTER TABLE more OWNER TO engine_owner", "table more is not in the backup"),
    "trigger": ("DROP TRIGGER trg_snapshots_immutable ON job_listing_snapshots", RULES),
    "trigger switched off": ("ALTER TABLE job_listing_snapshots DISABLE TRIGGER trg_snapshots_immutable", RULES),
    "constraint": ("ALTER TABLE resumes DROP CONSTRAINT resumes_file_sha256_check", RULES),
    "privilege": ("GRANT DELETE ON applications TO engine_app", RULES),
    "privilege on a column": ("REVOKE SELECT (label) ON resumes FROM engine_reader", RULES),
    "index": ("DROP INDEX ux_ingestion_batches_attempt", RULES),
    "view": ("ALTER VIEW v_listing_history RENAME TO v_old; CREATE VIEW v_listing_history AS SELECT * FROM v_old WHERE false; ALTER VIEW v_listing_history OWNER TO engine_owner", RULES),
    "function": ("CREATE OR REPLACE FUNCTION guard_ingestion_batch() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END $$", RULES),
    "owner": ("ALTER FUNCTION guard_ingestion_batch() OWNER TO engine_app", RULES),
    "numbering": ("SELECT setval('job_listings_job_id_seq', 1)", "job_listings_job_id_seq would repeat a number"),
    "batch": ("UPDATE ingestion_batches SET finished_at = finished_at + interval '1 second'", f"table ingestion_batches {CONTENT}"),
    "revision": ("UPDATE alembic_version SET version_num = '0002'", "schema is at 0002 instead of 0003"),
}


def test_every_difference_is_noticed(restored):
    settings, manifest = restored
    changed = settings.model_copy(update={"db_name": f"{DRILL_DATABASE}_changed"})
    missed = []
    for name, (statement, expected) in CHANGES.items():
        with connect(settings, Role.ADMIN, dbname="postgres", autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {changed.db_name} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {changed.db_name} TEMPLATE {settings.db_name} OWNER engine_owner")
        assert compare(changed, manifest) == []
        with connect(changed, Role.ADMIN) as conn:
            changed_rows = conn.execute(statement).rowcount
        assert not statement.startswith(("UPDATE", "DELETE")) or changed_rows > 0, f"{name}: the test changes nothing"
        problems = compare(changed, manifest)
        if not any(expected in problem for problem in problems):
            missed.append((name, problems))
    assert missed == []


def test_numbering_check_matches_what_an_insert_would_do(restored):
    settings, manifest = restored
    with connect(settings, Role.OWNER) as conn:
        highest = conn.execute("SELECT max(company_id) FROM companies").fetchone()[0]
        conn.execute("SELECT setval('companies_company_id_seq', %s, false)", (highest,))
        conn.commit()
        assert len(compare(settings, manifest)) == 1
        with pytest.raises(UniqueViolation):
            conn.execute("INSERT INTO companies (name, normalized_name) VALUES ('x', 'x')")


def test_backup_of_an_older_schema_is_restored_and_can_be_migrated(drill, tmp_path):
    with temporary_database() as name:
        settings = make_system(name, tmp_path / "system", all_tables=False)
        command.downgrade(alembic_config(settings), "0002")
        folder, keys = new_folder(tmp_path / "backups")
        result = create(settings, folder, make_repository(tmp_path / "repository"))
    shutil.rmtree(drill.settings.data_dir, ignore_errors=True)
    manifest = restore(drill.settings, folder, result.backup_id, keys[0], Durations())
    assert manifest.schema_revision == "0002" and compare(drill.settings, manifest) == []
    migrate(drill.settings)
    assert check_database(drill.settings, expected_revision()).problems == []


# --- refusal ------------------------------------------------------------------------------------

def test_only_the_drill_server_is_accepted_as_target(drill, tmp_path):
    real = get_settings()
    targets = {
        "the main database": real,
        "the main server under the names of a drill": real.model_copy(update={"db_name": DRILL_DATABASE, "db_container": CONTAINER, "data_dir": tmp_path}),
        "the main container": drill.settings.model_copy(update={"db_container": real.db_container}),
        "another database name": drill.settings.model_copy(update={"db_name": "automation_engine"}),
        "the project folder": drill.settings.model_copy(update={"data_dir": PROJECT_ROOT / "data"}),
    }
    accepted = []
    for name, target in targets.items():  # only the check, so that a broken one cannot do harm
        with suppress(NotIsolatedError):
            require_isolated(target)
            accepted.append(name)
    assert accepted == []
    require_isolated(drill.settings)


def test_restore_checks_its_target_before_anything_else(backup, tmp_path):
    _, folder, keys, backup_id = backup
    nowhere = get_settings().model_copy(update={"db_port": 1, "data_dir": tmp_path})
    with pytest.raises(NotIsolatedError):
        restore(nowhere, folder, backup_id, keys[0], Durations())


@pytest.mark.parametrize("part", ["database.dump.age", "manifest.json.age", "repository.bundle.age", "bronze"])
def test_damaged_backup_is_refused_before_anything_is_created(backup, restored, drill, tmp_path, part):
    _, folder, keys, backup_id = backup
    shutil.copytree(folder.root, tmp_path / "copy")
    copied = type(folder)(tmp_path / "copy")
    path = next((copied.root / "bronze").rglob("*.age")) if part == "bronze" else copied.root / "backups" / backup_id / part
    data = path.read_bytes()
    path.write_bytes(data[:len(data) // 2] + bytes([data[len(data) // 2] ^ 1]) + data[len(data) // 2 + 1:])
    with pytest.raises(DamagedBackupError, match="changed or damaged"):
        restore(drill.settings, copied, backup_id, keys[0], Durations())
    assert compare(drill.settings, restored[1]) == []  # the earlier restore was not touched


def test_wrong_configuration_is_noticed(backup, restored, drill, monkeypatch):
    """Everything is intact, but the manifest promises another configuration."""
    _, folder, keys, backup_id = backup
    _, manifest = restored
    promised = {name: part if "profile" not in name else part.model_copy(update={"sha256": "0" * 64}) for name, part in manifest.artifacts.items()}
    monkeypatch.setattr(manifests, "read", lambda *_: manifest.model_copy(update={"artifacts": promised}))
    with pytest.raises(DamagedBackupError, match="configuration/profile.yaml has other content"):
        restore(drill.settings, folder, backup_id, keys[0], Durations())


def test_wrong_key_and_missing_backup_are_refused(backup, drill, tmp_path):
    _, folder, _, backup_id = backup
    _, others = new_folder(tmp_path / "x")
    with pytest.raises(encryption.DecryptionError, match="does not open"):
        restore(drill.settings, folder, backup_id, others[0], Durations())
    with pytest.raises(EngineError, match="does not exist"):
        restore(drill.settings, folder, "20200101T000000Z-00000000", others[0], Durations())


def test_restore_that_fails_inside_postgresql_leaves_no_rows(backup, drill, monkeypatch):
    """The key and all hashes are right, but the program gets only a part of the dump, as when the connection breaks."""
    _, folder, keys, backup_id = backup
    original = encryption.decrypt

    def half(source, target, key):
        if "database.dump" not in str(getattr(source, "name", "")):
            return original(source, target, key)
        content = io.BytesIO()
        digests = original(source, content, key)
        target.write(content.getvalue()[:-2000])
        return digests

    monkeypatch.setattr(encryption, "decrypt", half)
    with pytest.raises(EngineError, match="pg_restore failed"):
        restore(drill.settings, folder, backup_id, keys[0], Durations())
    with connect(drill.settings, Role.OWNER) as conn:
        assert conn.execute("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace").fetchone() == (0,)


# --- isolation -------------------------------------------------------------------------------------

def test_drill_shares_nothing_with_the_main_project(drill):
    described = json.loads(docker("inspect", CONTAINER))[0]
    main = json.loads(docker("inspect", get_settings().db_container))[0]
    assert described["Config"]["Labels"]["com.docker.compose.project"] == DRILL_PROJECT != main["Config"]["Labels"]["com.docker.compose.project"]
    assert described["Image"] == main["Image"], "the drill must use the same PostgreSQL as the main system"
    assert [m["Name"] for m in described["Mounts"] if m["Type"] == "volume"] == [f"{DRILL_PROJECT}_pgdata"]
    assert list(described["NetworkSettings"]["Networks"]) == [f"{DRILL_PROJECT}_isolated"]
    assert not any(described["NetworkSettings"]["Ports"].values()) and not described["HostConfig"]["PortBindings"], "no port may be published"
    everything = docker("inspect", CONTAINER) + docker("exec", CONTAINER, "sh", "-c", "cat /proc/1/environ /run/secrets/*")
    everything += docker("exec", CONTAINER, "sh", "-c", "grep -rs . /run/secrets /etc/environment /docker-entrypoint-initdb.d || true")
    assert not [secret for secret in get_settings().secret_values() if secret in everything], "a password of the main system is in the drill container"
    own = {drill.settings.model_dump()[f"db_{role}_password"].get_secret_value() for role in ("admin", "owner", "app", "reader")}
    assert len(own) == 4 and not own & set(get_settings().secret_values())


def test_drill_container_cannot_reach_the_main_server(drill):
    settings = get_settings()
    main = json.loads(docker("inspect", settings.db_container))[0]
    address = next(iter(main["NetworkSettings"]["Networks"].values()))["IPAddress"]
    probe = "pg_isready -t 2 -h {} -p {}"
    assert "accepting" in docker("exec", settings.db_container, "sh", "-c", probe.format("host.docker.internal", settings.db_port)), "the control must reach it, or this test proves nothing"
    for host, port in (("host.docker.internal", settings.db_port), ("192.168.65.254", settings.db_port), (address, 5432)):
        answer = subprocess.run(["docker", "exec", CONTAINER, "sh", "-c", probe.format(host, port)], capture_output=True, text=True).stdout
        assert "accepting" not in answer and answer, f"{host}:{port} can be reached"


def test_main_passwords_do_not_open_the_drill_and_programs_get_only_drill_settings(drill, monkeypatch):
    main = get_settings()
    with pytest.raises(DatabaseUnavailableError):
        connect(main.model_copy(update={"db_port": drill.settings.db_port}), Role.APP, dbname="postgres")
    monkeypatch.setenv("ENGINE_DB_OWNER_PASSWORD", main.db_owner_password.get_secret_value())
    monkeypatch.setenv("PGHOST", "x")
    monkeypatch.setenv("COMPOSE_FILE", "x")
    given = drill.variables()
    assert not [s for s in main.secret_values() if s in given.values()] and "PGHOST" not in given and "COMPOSE_FILE" not in given
    assert given["ENGINE_DB_PORT"] == str(drill.settings.db_port) != str(main.db_port)


def test_slow_start_of_a_connection_is_no_failure(drill, monkeypatch):
    monkeypatch.setattr(restore_drill, "RELAY", f"sleep {get_settings().db_connect_timeout_seconds + 2};{restore_drill.RELAY}")
    with connect(drill.settings, Role.ADMIN, dbname="postgres") as conn:
        assert conn.execute("SELECT 1").fetchone() == (1,)
    # The restored code reads its settings from the environment.
    assert int(drill.variables()["ENGINE_DB_CONNECT_TIMEOUT_SECONDS"]) == drill.settings.db_connect_timeout_seconds


def test_killed_helper_process_does_not_restart_the_server(drill):
    """Without an init process, PostgreSQL takes an orphan for one of its own processes and ends all connections (E-017)."""
    with connect(drill.settings, Role.ADMIN, dbname="postgres") as conn:
        docker("exec", CONTAINER, "sh", "-c", "sleep 60 & kill $!")
        time.sleep(1)
        assert conn.execute("SELECT 1").fetchone() == (1,)


def test_crash_of_a_server_is_noticed(restored):
    """The comparison before and after a drill must see a crash of the main server, not only a restart."""
    settings, _ = restored
    before = main_system(settings)
    assert main_system(settings) == before
    with suppress(OperationalError), connect(settings, Role.ADMIN, dbname="postgres") as conn:
        docker("exec", CONTAINER, "kill", "-9", str(conn.info.backend_pid))
        conn.execute("SELECT 1")
    for _ in range(50):
        if after := main_system(settings):
            break
        time.sleep(0.2)
    assert [name for name in before if after[name] != before[name]] == ["the server was restarted or crashed"]


def test_compose_files_agree_on_the_image():
    images = [re.search(r"image: (\S+)", (PROJECT_ROOT / name).read_text(encoding="utf-8"))[1] for name in ("compose.yaml", "compose.drill.yaml", "compose.backup-test.yaml")]
    assert len(set(images)) == 1


def test_second_drill_is_refused_while_one_runs(drill):
    with pytest.raises(EngineError, match="Another restore drill"):
        DrillEnvironment().__enter__()
    require_isolated(drill.settings)  # and the running one is still there
