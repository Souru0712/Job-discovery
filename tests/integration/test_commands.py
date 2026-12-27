"""The commands as a person uses them, and the permission rules they must not get around."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from automation_engine.cli import app
from automation_engine.core.settings import PROJECT_ROOT, get_settings
from automation_engine.storage.database import Role, connect
from tools.schema_db import temporary_database

NOW = datetime.now(UTC).date()
ASSESSMENT = {"--by": "Sample Person", "--read-on": str(NOW), "--terms": "https://example.com/terms", "--automated-access": "permitted",
              "--data-retention": "not_addressed", "--decision": "approved", "--rationale": "test", "--review-due": str(NOW + timedelta(days=90))}


@pytest.fixture
def cli(database_name, tmp_path, monkeypatch):
    """Run a command in this process against a copy of the database."""
    with temporary_database(template=database_name) as name:
        for variable, value in {"ENGINE_DB_NAME": name, "ENGINE_DATA_DIR": str(tmp_path / "data"), "ENGINE_LOG_DIR": str(tmp_path / "logs")}.items():
            monkeypatch.setenv(variable, value)
        get_settings.cache_clear()

        def run(*args: str, answer: str | None = None, terminal: bool = True):
            monkeypatch.setattr("typer.testing._NamedTextIOWrapper.isatty", lambda self: terminal, raising=False)
            return CliRunner().invoke(app, list(args), input=answer)

        run.rows = lambda query: connect(get_settings(), Role.APP).execute(query).fetchall()
        run.logs = lambda: [json.loads(line) for file in (tmp_path / "logs").glob("*.jsonl") for line in file.read_text(encoding="utf-8").splitlines()]
        yield run
        get_settings.cache_clear()


def assess(cli, key: str = "csv:manual", answer: str | None = "", terminal: bool = True, **override: str):
    options = ASSESSMENT | {f"--{name.replace('_', '-')}": value for name, value in override.items()}
    return cli("source", "assess", key, *(part for pair in options.items() for part in pair), answer=f"{answer or key}\n", terminal=terminal)


def test_from_registration_to_import(cli, tmp_path):
    file = tmp_path / "jobs.csv"
    file.write_text("title,company,url\nEngineer,Sample Co,https://example.com/1\n,Sample Co,https://example.com/2\n", encoding="utf-8")
    assert "registered, disabled" in cli("source", "add", "csv:manual").stdout
    assert "already registered" in cli("source", "add", "csv:manual").stdout
    assert cli("source", "enable", "csv:manual").exit_code == 1
    assert cli("import", "csv", str(file)).exit_code == 1

    result = assess(cli)
    assert (result.exit_code, "Recorded" in result.stdout) == (0, True), result.output
    assert cli("import", "csv", str(file)).exit_code == 1  # approved, but not enabled yet
    assert cli("source", "enable", "csv:manual").exit_code == 0
    assert "may be collected" in cli("source", "list").stdout

    result = cli("import", "csv", str(file))
    assert result.exit_code == 0 and "2 records: 1 new, 0 changed, 0 unchanged, 1 rejected" in result.stdout
    assert "record 2: title: required" in result.stdout
    assert "nothing to do" in cli("import", "csv", str(file)).stdout
    assert "Nothing to recover" in cli("batch", "recover").stdout
    assert "1 batch(es) checked, 0 problem(s)" in cli("batch", "verify").stdout
    assert "not_modified" in cli("batch", "list").stdout

    assert cli("source", "disable", "csv:manual").exit_code == 0
    assert cli("import", "csv", str(file)).exit_code == 1


def test_problems_give_exit_code_1(cli, tmp_path):
    folder = tmp_path / "data" / "bronze"
    folder.mkdir(parents=True)
    (folder / "stranger.parquet").touch()
    assert cli("batch", "recover").exit_code == 1
    assert cli("batch", "verify").exit_code == 1
    assert cli("batch", "abandon", "00000000-0000-4000-8000-000000000000", "--reason", "x").exit_code == 1


@pytest.mark.parametrize("answer,terminal", [("csv:other", True), ("y", True), (None, False)])
def test_assessment_needs_a_person_at_a_terminal(cli, answer, terminal):
    cli("source", "add", "csv:manual")
    result = assess(cli, answer=answer, terminal=terminal)
    assert result.exit_code == 1, result.output
    assert cli.rows("SELECT count(*) FROM source_permission_assessments") == [(0,)]


def test_script_cannot_record_an_assessment(cli):
    """The same through a real pipe, as a scheduled job would try it."""
    cli("source", "add", "csv:manual")
    options = [part for pair in ASSESSMENT.items() for part in pair]
    done = subprocess.run([sys.executable, "-c", "from automation_engine.cli import app; app()", "source", "assess", "csv:manual", *options],
                          input="csv:manual\n", capture_output=True, text=True, cwd=PROJECT_ROOT, env=os.environ)
    assert done.returncode == 1 and "run this in a terminal" in done.stderr
    assert cli.rows("SELECT count(*) FROM source_permission_assessments") == [(0,)]


@pytest.mark.parametrize("override,message", [
    ({"automated_access": "prohibited"}, "cannot be approved"), ({"data_retention": "prohibited"}, "cannot be approved"), ({"rationale": " "}, "rationale is empty"),
    ({"by": " "}, "assessed_by is empty"), ({"read_on": str(NOW + timedelta(days=2))}, "in the future"), ({"review_due": str(NOW)}, "must be in the future"), ({"terms": "I looked"}, "must be a link"),
])
def test_incomplete_assessment_is_refused(cli, override, message):
    cli("source", "add", "greenhouse:sample")
    result = assess(cli, "greenhouse:sample", **override)
    assert result.exit_code == 1 and message in result.output
    assert cli.rows("SELECT count(*) FROM source_permission_assessments") == [(0,)]


def test_external_source_can_be_assessed_but_not_enabled(cli):
    cli("source", "add", "greenhouse:sample")
    assert assess(cli, "greenhouse:sample").exit_code == 0
    result = cli("source", "enable", "greenhouse:sample")
    assert result.exit_code == 1 and "no connector" in result.output
    assert cli.rows("SELECT is_enabled FROM job_sources") == [(False,)]
    assert "no connector yet" in cli("source", "list").stdout


def test_rejection_disables_and_history_keeps_both(cli):
    cli("source", "add", "csv:manual")
    assess(cli)
    cli("source", "enable", "csv:manual")
    assert assess(cli, decision="rejected", rationale="changed my mind").exit_code == 0
    assert cli.rows("SELECT is_enabled FROM job_sources") == [(False,)]
    history = cli("source", "history", "csv:manual").stdout
    assert history.index("changed my mind") < history.index("approved")


@pytest.mark.parametrize("key", ["csv", "CSV:manual", "unknown:x", "csv:../x", "csv:" + "x" * 60, "csv:a b"])
def test_invalid_source_keys_are_refused(cli, key):
    assert cli("source", "add", key).exit_code == 1
    assert cli.rows("SELECT count(*) FROM job_sources") == [(0,)]


def test_logs_hold_no_job_content(cli, tmp_path):
    cli("source", "add", "csv:manual")
    assess(cli)
    cli("source", "enable", "csv:manual")
    file = tmp_path / "jobs.csv"
    file.write_text("title,company,url,salary_min\nSECRETTITLE,SECRETCOMPANY,https://example.com/SECRETURL,SECRETSALARY\nSECRETTITLE,SECRETCOMPANY,https://example.com/SECRETURL,\n", encoding="utf-8")
    assert cli("import", "csv", str(file)).exit_code == 0
    assert cli.logs() and "SECRET" not in json.dumps(cli.logs())
    assert "SECRET" not in str(cli.rows("SELECT error_message FROM ingestion_rejects"))
