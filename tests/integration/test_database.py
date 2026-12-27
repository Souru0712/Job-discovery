"""Connecting, bootstrapping and checking the real server."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import SecretStr

from automation_engine.core.errors import ConfigurationError, DatabaseUnavailableError
from automation_engine.core.settings import PROJECT_ROOT
from automation_engine.storage.bootstrap import bootstrap
from automation_engine.storage.database import Role, check_database, connect
from automation_engine.storage.migrations import expected_revision
from tools.schema_db import temporary_database


def test_connections_use_utc_and_limits(settings, database_name):
    with connect(settings, Role.APP, dbname=database_name) as conn:
        row = conn.execute("SELECT current_user, current_setting('TimeZone'), current_setting('statement_timeout'), current_setting('application_name')").fetchone()
    assert row == ("engine_app", "UTC", f"{settings.db_statement_timeout_seconds // 60}min", "automation_engine:app")


def test_server_uses_checksums_c_collation_and_scram(settings):
    with connect(settings, Role.ADMIN, dbname="postgres") as conn:
        assert conn.execute("SELECT current_setting('data_checksums'), (SELECT datcollate FROM pg_database WHERE datname = 'postgres')").fetchone() == ("on", "C")
        assert conn.execute("SELECT bool_and(rolpassword LIKE 'SCRAM-SHA-256$%') FROM pg_authid WHERE rolname LIKE 'engine\\_%'").fetchone() == (True,)


def test_wrong_password_fails_at_once_without_revealing_it(settings):
    wrong = settings.model_copy(update={"db_app_password": SecretStr("wrong-password-value")})
    started = time.monotonic()
    with pytest.raises(DatabaseUnavailableError, match="password authentication failed") as caught:
        connect(wrong, Role.APP, wait_seconds=30)
    assert time.monotonic() - started < 5
    assert "wrong-password-value" not in str(caught.value)


def test_unreachable_server_is_retried_until_the_deadline(settings):
    closed = settings.model_copy(update={"db_port": 1})
    started = time.monotonic()
    with pytest.raises(DatabaseUnavailableError, match="127.0.0.1:1"):
        connect(closed, Role.APP, wait_seconds=1)
    assert time.monotonic() - started >= 0.5


def test_missing_password_names_the_variable(settings):
    with pytest.raises(ConfigurationError, match="ENGINE_DB_OWNER_PASSWORD"):
        connect(settings.model_copy(update={"db_owner_password": None}), Role.OWNER)


def test_bootstrap_can_be_repeated(settings, database_name):
    assert bootstrap(settings, database_name) == []


def test_parallel_bootstraps_do_not_collide(settings, database_name):
    with ThreadPoolExecutor(6) as pool:
        assert list(pool.map(lambda _: bootstrap(settings, database_name), range(18))) == [[]] * 18


def test_check_reports_a_database_that_was_never_migrated(settings):
    with temporary_database(migrated=False) as name:
        status = check_database(settings.model_copy(update={"db_name": name}), expected_revision())
    assert status.revision is None and "engine db migrate" in status.problems[0]


def run_cli(*args: str, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", "from automation_engine.cli import app; app()", *args], cwd=PROJECT_ROOT,
                          env={**os.environ, **env}, capture_output=True, text=True, encoding="utf-8", timeout=60)


def test_cli_sets_up_and_checks_a_database(database_name, tmp_path):
    env = {"ENGINE_DB_NAME": database_name, "ENGINE_LOG_DIR": str(tmp_path)}
    for command in (("db", "bootstrap"), ("db", "migrate"), ("db", "check"), ("config", "check")):
        result = run_cli(*command, **env)
        assert result.returncode == 0, result.stderr
    assert "sample data" in result.stdout


def test_cli_failure_is_an_exit_code_and_a_log_entry(tmp_path):
    result = run_cli("db", "check", ENGINE_DB_PORT="1", ENGINE_LOG_DIR=str(tmp_path))
    assert result.returncode == 1 and "Traceback" not in result.stderr
    assert '"level": "ERROR"' in next(tmp_path.glob("engine-*.jsonl")).read_text(encoding="utf-8")


def test_cli_explains_an_invalid_setting():
    result = run_cli("db", "check", ENGINE_DB_PORT="99999")
    assert result.returncode == 1 and "ENGINE_DB_PORT" in result.stderr
