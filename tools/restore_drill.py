"""Restore a backup into an isolated Docker project and prove that it equals the original: python -m tools.restore_drill <folder> --key-file <file>

This program runs on the host and is the only part that knows both sides. The drill container has no way to the main server:
its network has no exit, no port is published, and it never receives a password of the main system. The main database is only
read, before and after, to show that nothing changed.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Thread

import psycopg
from pyrage.x25519 import Identity

from automation_engine.cli.backup import read_key
from automation_engine.core.errors import DatabaseUnavailableError, EngineError, describe_error
from automation_engine.core.settings import PROJECT_ROOT, Settings, get_settings
from automation_engine.storage import fingerprint, repository
from automation_engine.storage.backup_folder import BackupFolder, exclusive
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.backup.restore import (
    DRILL_DATABASE,
    DRILL_PROJECT,
    Durations,
    compare,
    restore,
    restore_repository,
)

CONTAINER = f"{DRILL_PROJECT}-postgres-1"
LABEL = f"label=com.docker.compose.project={DRILL_PROJECT}"
KINDS = {"container": ["ps", "--all", "--quiet", "--no-trunc"], "volume": ["volume", "ls", "--quiet"], "network": ["network", "ls", "--quiet", "--no-trunc"]}
# One process without children, see E-017. It passes bytes between its input and output and the server in the same container.
RELAY = r"""
my $s = IO::Socket::INET->new("127.0.0.1:5432") or die; my $r = ""; vec($r, 0, 1) = 1; vec($r, fileno($s), 1) = 1;
while (select(my $w = $r, undef, undef, undef)) {
    for ([*STDIN, $s], [$s, *STDOUT]) {
        my ($in, $out) = @$_; next unless vec($w, fileno($in), 1); sysread($in, my $b, 65536) or exit;
        while (length $b) { my $n = syswrite($out, $b) or exit; substr($b, 0, $n) = "" }
    }
}"""


def clean_environment() -> dict[str, str]:
    """Return the environment without anything that describes the main system or could redirect Docker or PostgreSQL."""
    return {name: value for name, value in os.environ.items() if not name.upper().startswith(("ENGINE_", "DRILL_", "COMPOSE_", "PG"))}


def docker(*arguments: str) -> str:
    result = subprocess.run(["docker", *arguments], capture_output=True, text=True, encoding="utf-8", env=clean_environment())
    if result.returncode:
        raise EngineError(f"docker {arguments[0]} failed: {result.stderr.strip()[-300:]}")
    return result.stdout


def compose(*arguments: str, password: str = "unused") -> None:
    """Run Compose for the drill project. Name and file are fixed, so no other project can be meant."""
    command = ["docker", "compose", "--project-name", DRILL_PROJECT, "--file", str(PROJECT_ROOT / "compose.drill.yaml"), "--env-file", os.devnull, *arguments]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", env=clean_environment() | {"DRILL_ADMIN_PASSWORD": password})
    if result.returncode:
        raise EngineError(f"docker compose {arguments[0]} failed for {DRILL_PROJECT}: {result.stderr.strip()[-500:]}")


def drill_resources() -> list[str]:
    """Return everything in Docker that carries the label of the drill project."""
    return [f"{kind} {name}" for kind, command in KINDS.items() for name in docker(*command, "--filter", LABEL).split()]


def other_resources() -> dict[str, str]:
    """Return every container, volume and network that does not belong to the drill, and since when each container runs."""
    own = set(drill_resources())
    found = {f"{kind} {name}": "" for kind, command in KINDS.items() for name in docker(*command).split() if f"{kind} {name}" not in own}
    if containers := [name.split()[1] for name in found if name.startswith("container ")]:
        # A container of another project can disappear between the two commands; that is a difference to report, not an error.
        result = subprocess.run(["docker", "inspect", "--format", "{{.Id}} {{.State.Status}} {{.State.StartedAt}}", *containers], capture_output=True, text=True)
        found |= {f"container {line.split()[0]}": line for line in result.stdout.splitlines()}
    return found


class Tunnel:
    """Lets this computer reach the server in the drill container although no port is published."""

    def __init__(self) -> None:
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._listener.getsockname()[1]
        self._relays: list[subprocess.Popen] = []
        Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            relay = subprocess.Popen(["docker", "exec", "--interactive", CONTAINER, "perl", "-MIO::Socket::INET", "-e", RELAY], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            self._relays.append(relay)
            Thread(target=self._pump, args=(client.recv, relay.stdin.write, relay.stdin.close), daemon=True).start()
            Thread(target=self._pump, args=(relay.stdout.read, client.sendall, client.close), daemon=True).start()

    @staticmethod
    def _pump(read, write, close) -> None:
        with suppress(OSError, ValueError):  # either side may close first
            while data := read(65536):
                write(data)
        with suppress(OSError):
            close()

    def close(self) -> None:
        self._listener.close()
        for relay in self._relays:
            if relay.poll() is None:
                relay.kill()
            relay.wait()


class DrillEnvironment:
    """The isolated environment. Leaving the block removes all of it, whatever happened inside."""

    def __init__(self) -> None:
        temporary = Path(tempfile.gettempdir())
        self._lock = exclusive(temporary / f"{DRILL_PROJECT}.lock", "Another restore drill is running")
        self._prefix = f"{DRILL_PROJECT}-"
        self._temporary = temporary

    def __enter__(self) -> DrillEnvironment:
        self._lock.__enter__()
        self.tunnel = None
        try:
            self.removed = self.clean_up()  # what a drill left that was killed; with the lock held nobody uses it
            self.folder = Path(tempfile.mkdtemp(prefix=self._prefix))
            passwords = {f"db_{role}_password": secrets.token_urlsafe(24) for role in ("admin", "owner", "app", "reader")}
            compose("up", "--detach", "--wait", password=passwords["db_admin_password"])
            self.tunnel = Tunnel()
            # Every connection starts a process in the container first. On a busy computer that alone can take seconds.
            self.settings = Settings(_env_file=None, db_host="127.0.0.1", db_port=self.tunnel.port, db_name=DRILL_DATABASE, db_container=CONTAINER, **passwords, db_connect_timeout_seconds=30,
                                     data_dir=self.folder / "data", config_dir=self.folder / "config", log_dir=self.folder / "logs", backup_dir=None)
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            if self.tunnel:
                self.tunnel.close()
            self.clean_up()
        finally:
            self._lock.__exit__(None, None, None)

    def clean_up(self) -> list[str]:
        """Remove the drill project and its folders, and return what was there. Nothing else is ever removed."""
        found = drill_resources()
        if found:
            compose("down", "--volumes", "--timeout", "2")
        if left := drill_resources():
            raise EngineError(f"The drill left something behind: {', '.join(left)}")
        for folder in self._temporary.glob(f"{self._prefix}*/"):
            found.append(f"folder {folder}")
            shutil.rmtree(folder, onexc=_remove_read_only)
        return found

    def variables(self) -> dict[str, str]:
        """Return the environment of a program that must use this environment, however it looks for settings."""
        s = self.settings
        named = {"DB_HOST": s.db_host, "DB_PORT": s.db_port, "DB_NAME": s.db_name, "DB_CONNECT_TIMEOUT_SECONDS": s.db_connect_timeout_seconds, "DATA_DIR": s.data_dir, "CONFIG_DIR": s.config_dir, "LOG_DIR": s.log_dir}
        named |= {f"DB_{role}_PASSWORD": getattr(s, f"db_{role.lower()}_password").get_secret_value() for role in ("ADMIN", "OWNER", "APP", "READER")}
        return clean_environment() | {f"ENGINE_{name}": str(value) for name, value in named.items()}


def _remove_read_only(function, path, error) -> None:
    """Git marks its files read-only, which Windows does not delete."""
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(path, stat.S_IWRITE)
    function(path)


def main_system(settings: Settings) -> dict[str, object] | None:
    """Describe the main database and its Bronze folder without changing anything, or return None if it cannot be reached."""
    try:
        with connect(settings, Role.APP) as conn:
            conn.read_only = True
            # After a crash, the server restarts its processes but keeps its start time. It does reset its statistics.
            started = conn.execute("SELECT pg_postmaster_start_time(), stats_reset FROM pg_stat_bgwriter").fetchone()
            tables = fingerprint.contents(conn)
    except DatabaseUnavailableError:
        return None
    files = {str(path): (path.stat().st_size, path.stat().st_mtime_ns) for path in (settings.data_dir / "bronze").rglob("*") if path.is_file()}
    return {"the server was restarted or crashed": started, "the tables": tables, "the Bronze files": files}


@dataclass
class Result:
    """What the drill found, and how long each step took."""

    backup_id: str
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    durations: Durations = field(default_factory=Durations)
    recovery_seconds: float = 0


def run_code(environment: DrillEnvironment, code: Path, python: str, *arguments: str) -> str:
    """Run a command of the restored code against the restored data."""
    result = subprocess.run([python, "-c", "import sys; from automation_engine.cli import app; app(sys.argv[1:])", *arguments], cwd=code,
                            capture_output=True, text=True, encoding="utf-8", env=environment.variables() | {"PYTHONPATH": str(code / "src"), "PYTHONUTF8": "1"})
    if result.returncode:
        raise EngineError(f"`engine {' '.join(arguments)}` failed with the restored code: {(result.stderr or result.stdout).strip()[-500:]}")
    return result.stdout.strip()


def check_code(environment: DrillEnvironment, code: Path, commit: str, full: bool, durations: Durations) -> list[str]:
    """Let the code from the backup work with the data from the backup. Return its answers."""
    if not repository.contains(PROJECT_ROOT, commit):
        # Anyone can encrypt a file with a public key. Code that this project does not know is not started.
        return [f"The restored code was not started, because this project does not know its commit {commit[:12]}"]
    python = sys.executable
    if full:
        with durations.step("install packages"):
            subprocess.run([python, "-m", "venv", environment.folder / "venv"], check=True, env=clean_environment())
            python = str(next((environment.folder / "venv").glob("*/python*")))
            # The same command as in the runbook, so that the drill shows whether those instructions still work.
            result = subprocess.run([python, "-m", "pip", "install", "--quiet", "--require-hashes", "-r", code / "requirements.lock"], capture_output=True, text=True, env=clean_environment())
            if result.returncode:
                raise EngineError(f"The packages could not be installed: {result.stderr.strip()[-500:]}")
    with durations.step("check with restored code"):
        where = subprocess.run([python, "-c", "import automation_engine; print(automation_engine.__file__)"], capture_output=True, text=True, cwd=code, env=environment.variables() | {"PYTHONPATH": str(code / "src")})
        if not Path(where.stdout.strip() or ".").resolve().is_relative_to(code.resolve()):
            raise EngineError("Python would not use the restored code")
        # An import can be unfinished at the moment of a backup, and `batch verify` rightly complains about it. Recovery finishes
        # it, as after a real restore. The comparison with the original is over by now, so this cannot hide a difference.
        commands = (("db", "migrate"), ("db", "check"), ("batch", "recover"), ("batch", "verify"))
        answers = [run_code(environment, code, python, *command) for command in commands]
        return [answer for answer in answers if answer]


def run_drill(main: Settings, folder: BackupFolder, backup_id: str, key: Identity, full: bool = False) -> Result:
    """Restore, compare, clean up, and record the result in the backup folder."""
    result = Result(backup_id)
    problems, step = result.problems, result.durations.step
    others = other_resources()
    before = main_system(main)
    try:
        started = time.perf_counter()
        environment = DrillEnvironment()
        with step("start server"):
            environment.__enter__()
        try:
            if environment.removed:
                result.notes.append(f"Removed what an interrupted drill had left: {', '.join(environment.removed)}")
            manifest = restore(environment.settings, folder, backup_id, key, result.durations)
            code = environment.folder / "code"
            with step("restore code"):
                bundle = environment.folder / "repository.bundle"
                restore_repository(folder, backup_id, key, manifest, bundle)
                subprocess.run(["git", "clone", "--quiet", "--no-checkout", str(bundle), str(code)], check=True, capture_output=True, env=clean_environment())
                subprocess.run(["git", "-C", str(code), "checkout", "--quiet", "--detach", manifest.git_commit], check=True, capture_output=True, env=clean_environment())
            with step("compare with the original"):
                problems += compare(environment.settings, manifest)
            problems += [f"not in the backup, because it was {gap.reason}: {gap.path}" for gap in manifest.gaps]
            if not problems:
                result.notes += check_code(environment, code, manifest.git_commit, full, result.durations)
            if manifest.has_uncommitted_changes:
                result.notes.append("When the backup was made, some changes were not committed; they are not in it")
        finally:
            result.recovery_seconds = round(time.perf_counter() - started, 2)
            with step("clean up"):
                environment.__exit__(None, None, None)
    except (EngineError, psycopg.Error, OSError) as error:
        problems.append(describe_error(error))
    except subprocess.CalledProcessError as error:
        problems.append(f"{error.cmd[0]} {error.cmd[1]} failed: {(error.stderr or b'').decode(errors='replace').strip()[-300:]}")
    is_restored = not problems
    if before is None:
        result.notes.append("The main database could not be reached, so it was not compared before and after")
    elif (after := main_system(main)) != before:
        changed = [name for name in before if not after or after[name] != before[name]]
        problems.append(f"The main system changed during the drill ({', '.join(changed)}). The drill only reads it; was something else running?")
    if changed := sorted(others.items() ^ other_resources().items()):
        problems.append(f"Other Docker resources changed during the drill: {', '.join(sorted({name for name, _ in changed}))}. The drill does not touch them")
    with folder.lock():  # this record is readable without a key, so it counts problems and does not name them
        folder.record(backup_id, "restored", is_restored, problems=len(problems), seconds=result.durations.seconds, recovery_seconds=result.recovery_seconds, full=full)
    return result


def main() -> int:
    """Run one drill and print the result."""
    parser = argparse.ArgumentParser(description="Restore a backup into an isolated Docker project and compare it with the original")
    parser.add_argument("folder", type=Path, nargs="?", help="default: ENGINE_BACKUP_DIR")
    parser.add_argument("--id", help="default: the newest backup")
    parser.add_argument("--key-file", type=Path, default=Path("-"), help="file with a private key; without it, the key is asked for and not shown")
    parser.add_argument("--full", action="store_true", help="also install all packages into a new environment, as on an empty computer")
    arguments = parser.parse_args()
    try:
        settings = get_settings()
        if not (root := arguments.folder or settings.backup_dir):
            raise EngineError("Name a backup folder, or set ENGINE_BACKUP_DIR")
        folder = BackupFolder(root)
        result = run_drill(settings, folder, arguments.id or folder.newest(), read_key(arguments.key_file), arguments.full)
    except EngineError as error:
        print(describe_error(error), file=sys.stderr)
        return 1
    print(json.dumps({"backup": result.backup_id, "seconds": result.durations.seconds, "recovery_seconds": result.recovery_seconds}, indent=1))
    for note in result.notes:
        print(f"note: {note}")
    for problem in result.problems:
        print(f"PROBLEM: {problem}")
    print("The backup was restored, and equals the original" if not result.problems else "The drill failed")
    return int(bool(result.problems))


if __name__ == "__main__":
    raise SystemExit(main())
