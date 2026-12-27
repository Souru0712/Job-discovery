"""The synthetic system for the backup exercise: complete, recognizable as invented, and separate from the real one."""
from __future__ import annotations

import json
import re

import pytest

from automation_engine.core.errors import EngineError
from automation_engine.core.settings import PROJECT_ROOT, Settings, get_settings
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.backup.create import create
from tests.backup_sample import new_folder
from tools import backup_test, synthetic_data
from tools.schema_db import temporary_database

FAKE = {role: f"synthetic-{role}" for role in backup_test.ROLES}


@pytest.fixture(scope="module")
def filled(tmp_path_factory):
    base = tmp_path_factory.mktemp("synthetic")
    with temporary_database() as name:
        settings = get_settings().model_copy(update={"db_name": name, "data_dir": base / "data", "config_dir": base / "config", "log_dir": base / "logs"})
        yield settings, synthetic_data.fill(settings, base)


@pytest.fixture
def fake_passwords(tmp_path, monkeypatch):
    monkeypatch.setattr(backup_test, "PASSWORDS", tmp_path / "passwords.json")
    backup_test.PASSWORDS.write_text(json.dumps(FAKE))


def test_every_table_and_every_kind_of_history_is_filled(filled):
    settings, rows = filled
    assert min(rows.values()) > 0 and rows["job_listings"] == 750 and rows["job_evaluations"] == 2 * 749
    with connect(settings, Role.READER) as conn:
        def found(query):
            return {row[0] for row in conn.execute(query)}
        assert found("SELECT status FROM ingestion_batches") == {"loaded", "not_modified", "failed"}
        assert found("SELECT change_type FROM job_listing_snapshots") == {"new", "changed"}
        assert found("SELECT filter_outcome FROM job_evaluations") == {"passed", "excluded", "unknown"}
        assert found("SELECT gap_type FROM skill_gap_assessments") == {"met", "missing", "insufficient_proficiency", "no_evidence"}
        assert found("SELECT event_type FROM application_events") == {"status_change", "interview", "follow_up", "note"}
        assert found("SELECT event_source FROM application_events") == {"user", "system", "correction"}
        assert found("SELECT status FROM job_match_candidates") == {"pending", "accepted", "rejected"}
        assert found("SELECT count(*) FROM applications GROUP BY job_id") == {1, 2}
        assert found("SELECT overall_score IS NULL FROM job_evaluations") == {True, False}


def test_everything_is_labelled_as_invented(filled):
    settings, _ = filled
    unlabelled = {
        "companies": "name NOT LIKE 'Fictional %'", "source_listings": "source_url NOT LIKE 'https://example.com/%'", "job_sources": "source_key NOT LIKE 'csv:synthetic-%'",
        "job_listing_snapshots": "description_text NOT LIKE 'SYNTHETIC ADVERT %'", "source_permission_assessments": "assessed_by <> 'Synthetic Person'", "profile_versions": "NOT is_sample",
        "preference_versions": "NOT is_sample", "resumes": "label <> 'synthetic'", "application_events": "notes NOT LIKE 'SYNTHETIC%'", "job_evaluation_details": "explanation NOT LIKE 'SYNTHETIC%'",
        "ai_invocations": "purpose NOT LIKE 'SYNTHETIC%' OR input_tokens IS NOT NULL",
    }  # fmt: skip
    with connect(settings, Role.APP) as conn:
        assert {table: conn.execute(f"SELECT count(*) FROM {table} WHERE {condition}").fetchone()[0] for table, condition in unlabelled.items()} == dict.fromkeys(unlabelled, 0)


def test_a_database_with_content_is_not_filled_again(filled, tmp_path):
    settings, _ = filled
    with pytest.raises(EngineError, match="is not empty"):
        synthetic_data.fill(settings.model_copy(update={"data_dir": tmp_path / "data", "config_dir": tmp_path / "config"}), tmp_path)


def test_programs_get_every_setting_of_the_synthetic_system(fake_passwords):
    synthetic, real = backup_test.synthetic_settings(), get_settings()
    given = {name: value for name, value in backup_test.variables(synthetic).items() if name.startswith("ENGINE_")}
    assert {name.removeprefix("ENGINE_").lower() for name in given} == set(Settings.model_fields), "a missing one would come from the real .env"
    assert not set(given.values()) & set(real.secret_values())
    for name in ("db_port", "db_name", "db_container", "data_dir", "config_dir", "log_dir", "backup_dir"):
        assert getattr(synthetic, name) != getattr(real, name), name
    main, test = ((PROJECT_ROOT / name).read_text(encoding="utf-8") for name in ("compose.yaml", "compose.backup-test.yaml"))
    assert re.search(r"^name: (\S+)", main, re.M)[1] != re.search(r"^name: (\S+)", test, re.M)[1] == backup_test.PROJECT
    assert f"127.0.0.1:{synthetic.db_port}:5432" in test and f"cluster_name={backup_test.PROJECT}" in test


def test_the_real_server_is_refused():
    with pytest.raises(EngineError, match="is not the synthetic one"):
        backup_test.require_synthetic(get_settings())


def test_backup_with_a_real_password_in_its_configuration_is_refused(fake_passwords, tmp_path, monkeypatch):
    synthetic = backup_test.synthetic_settings().model_copy(update={"config_dir": tmp_path})
    monkeypatch.setattr(backup_test, "synthetic_settings", lambda: synthetic)
    monkeypatch.setattr(backup_test.subprocess, "run", lambda *_, **__: pytest.fail("the backup was started"))
    (tmp_path / "profile.yaml").write_text(f"note: {get_settings().secret_values()[0]}\n")
    with pytest.raises(EngineError, match=r"profile.yaml contains a password") as refused:
        backup_test.run_engine(["backup", "create"])
    assert get_settings().secret_values()[0] not in str(refused.value)


def test_an_existing_system_is_never_replaced(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(backup_test, "ROOT", tmp_path)
    monkeypatch.setattr(backup_test, "remove", lambda: pytest.fail("something was removed"))
    assert backup_test.main(["create"]) == 1 and "exists already" in capsys.readouterr().err
    assert backup_test.main(["unknown"]) == 2


def test_backup_of_the_synthetic_system_is_complete(filled, tmp_path):
    settings, rows = filled
    folder, _ = new_folder(tmp_path / "backups")
    result = create(settings, folder)
    assert (result.rows, result.bronze_files, result.gaps, result.problems) == (sum(rows.values()), 4, [], [])
