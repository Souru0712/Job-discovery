"""A separate system with invented records, for trying backup and restore: python -m tools.backup_test create|start|engine|drill|remove

It has its own server, port, database, passwords and folders. `engine` and `drill` run the normal programs against it and hand
over every setting, so that nothing is taken from the .env of the real system. See docs/external_disk_exercise.md.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys

from pydantic import SecretStr

from automation_engine.core.errors import EngineError, describe_error
from automation_engine.core.settings import PROJECT_ROOT, Settings, get_settings
from automation_engine.storage import repository
from automation_engine.storage.bootstrap import bootstrap
from automation_engine.storage.database import Role, check_database, connect
from automation_engine.storage.migrations import expected_revision, migrate
from tools import synthetic_data
from tools.restore_drill import clean_environment, docker

PROJECT = "automation-engine-backup-test"
DATABASE = "automation_engine_backup_test"
PORT = 5440
ROOT = PROJECT_ROOT / "backup_test"  # ignored by Git
PASSWORDS = ROOT / "passwords.json"
ROLES = ("admin", "owner", "app", "reader")
RUN_ENGINE = "import sys; from automation_engine.cli import app; app(sys.argv[1:])"


def synthetic_settings() -> Settings:
    """Return the settings of the synthetic system. Only its passwords are in a file."""
    try:
        passwords = json.loads(PASSWORDS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise EngineError("There is no synthetic system. Make one with `python -m tools.backup_test create`") from None
    return Settings(_env_file=None, db_host="127.0.0.1", db_port=PORT, db_name=DATABASE, db_container=f"{PROJECT}-postgres-1", data_dir=ROOT / "data", config_dir=ROOT / "config",
                    log_dir=ROOT / "logs", backup_dir=ROOT / "backups", log_level="INFO", **{f"db_{role}_password": passwords[role] for role in ROLES})


def variables(settings: Settings) -> dict[str, str]:
    """Return an environment that names every setting, because a missing one would be read from the real .env."""
    named = {f"ENGINE_{name.upper()}": value.get_secret_value() if isinstance(value, SecretStr) else value for name, value in settings}
    if missing := [name for name, value in named.items() if value is None]:
        raise EngineError(f"Not set for the synthetic system: {', '.join(missing)}")
    return clean_environment() | {name: str(value) for name, value in named.items()}


def compose(*arguments: str, password: str = "unused") -> None:
    """Run Compose for this project. Name and file are fixed, so no other project can be meant."""
    command = ["docker", "compose", "--project-name", PROJECT, "--file", str(PROJECT_ROOT / "compose.backup-test.yaml"), "--env-file", os.devnull, *arguments]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", env=clean_environment() | {"BACKUP_TEST_ADMIN_PASSWORD": password})
    if result.returncode:
        raise EngineError(f"docker compose {arguments[0]} failed for {PROJECT}: {result.stderr.strip()[-500:]}")


def require_synthetic(settings: Settings) -> None:
    """Refuse every server except the one that was started for this purpose."""
    with connect(settings, Role.ADMIN, dbname="postgres", wait_seconds=30) as conn:
        if conn.execute("SELECT current_setting('cluster_name')").fetchone() != (PROJECT,):
            raise EngineError(f"The server on port {settings.db_port} is not the synthetic one")


def start() -> Settings:
    settings = synthetic_settings()
    compose("up", "--detach", "--wait", password=settings.db_admin_password.get_secret_value())
    require_synthetic(settings)
    return settings


def create() -> None:
    """Build the system from nothing. A half-built one is removed again, so that it is never taken for a complete one."""
    if ROOT.exists() or docker("volume", "ls", "--quiet", "--filter", f"label=com.docker.compose.project={PROJECT}").strip():
        raise EngineError("A synthetic system exists already. To start again, run `python -m tools.backup_test remove` first")
    ROOT.mkdir()
    try:
        PASSWORDS.write_text(json.dumps({role: secrets.token_urlsafe(24) for role in ROLES}), encoding="utf-8")
        settings = start()
        bootstrap(settings)
        migrate(settings)
        rows = synthetic_data.fill(settings, ROOT)
        if problems := check_database(settings, expected_revision()).problems:
            raise EngineError("; ".join(problems))
    except BaseException:
        remove()
        raise
    for name, count in rows.items():
        print(f"{count:>7} {name}")
    print(f"{sum(rows.values()):>7} rows in {len(rows)} tables, all invented. Database {DATABASE} on 127.0.0.1:{PORT}, files in {ROOT}")


def remove() -> None:
    """Delete the synthetic server with its volume, and its folder, including the backups in it."""
    compose("down", "--volumes")
    if ROOT.exists():
        shutil.rmtree(ROOT)


def run_engine(arguments: list[str]) -> int:
    """Run an `engine` command against the synthetic system."""
    settings = synthetic_settings()
    if arguments[:2] == ["backup", "create"]:
        # The command itself searches for the passwords of the system it backs up. This backup must not hold the real ones either.
        repository.refuse_secrets(PROJECT_ROOT, list(settings.config_dir.glob("*.yaml")), get_settings().secret_values())
    return subprocess.run([sys.executable, "-c", RUN_ENGINE, *arguments], env=variables(settings)).returncode


def run_drill(arguments: list[str]) -> int:
    """Run the restore drill with the synthetic system as the original."""
    return subprocess.run([sys.executable, "-m", "tools.restore_drill", *arguments], env=variables(synthetic_settings())).returncode


def main(arguments: list[str]) -> int:
    commands = {"create": create, "start": start, "remove": remove}
    try:
        match arguments:
            case [name] if name in commands:
                commands[name]()
                print(f"{PROJECT}: {name} done")
                return 0
            case ["engine", *rest] if rest:
                return run_engine(rest)
            case ["drill", *rest]:
                return run_drill(rest)
    except EngineError as error:
        print(describe_error(error), file=sys.stderr)
        return 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
