"""Interrupt creating, copying, checking and restoring of backups at every step.

After each case: no incomplete backup looks complete, nothing that existed before has changed, nothing is readable, and
repeating the command succeeds and leaves no trace of the interruption.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from automation_engine.core import encryption
from automation_engine.core.settings import PROJECT_ROOT
from automation_engine.storage.backup_folder import BackupFolder
from automation_engine.workflows.backup import manifest
from automation_engine.workflows.backup.create import create
from automation_engine.workflows.backup.verify import check
from tests.backup_sample import MARK, csv, file_contents, import_csv, make_repository, make_system, new_folder
from tests.failure_injection.backup_faults import BackupFaults, Job
from tests.failure_injection.faults import KILLED
from tools.restore_drill import DrillEnvironment, main_system
from tools.schema_db import temporary_database


@dataclass(frozen=True)
class Scenario:
    """A command, the folder every case copies, and what an uninterrupted run does."""

    job: Job
    base: Path
    key: str
    steps: tuple[str, ...]
    durable: tuple[bool, ...]

    def placed(self, place: Path, number: int) -> Job:
        """Return the job on its own copy of everything it may change."""
        paths = {name: str(place / Path(getattr(self.job, name)).name) for name in ("folder", "target") if getattr(self.job, name)}
        settings = {name: str(place / Path(value).name) if name == "data_dir" else value for name, value in self.job.settings.items()}
        if self.job.flow == "restore":  # every case has its own database on the drill server
            settings["db_name"] = f"{settings['db_name']}_{number}"
        return replace(self.job, settings=settings, **paths)


@dataclass(frozen=True)
class Case:
    scenario: Scenario
    mode: str
    at: int
    persistent: bool = False


def learned(scenario: Scenario) -> Scenario:
    """Run the command once without a fault, on its own copy, to learn its steps."""
    place = scenario.base.parent / f"reference_{scenario.job.flow}"
    shutil.copytree(scenario.base, place)
    counting = BackupFaults("nothing")
    assert scenario.placed(place, 0).run(counting) == []
    shutil.rmtree(place)
    return replace(scenario, steps=tuple(counting.steps), durable=tuple(counting.durable))


def described(folder: BackupFolder, key) -> list:
    """Return what each backup of a folder contains, without ids and times."""
    result = []
    for backup_id in folder.backups():
        found = manifest.read(folder, backup_id, key)
        result.append((found.tables, found.batches, [(f.path, f.sha256) for f in found.bronze_files], found.git_commit, found.gaps, sorted(found.artifacts)))
    return result


def unreadable(root: Path) -> list[str]:
    """Return files that hold readable content. A file of a killed process can be empty, but never plain."""
    records = ("backup-folder.json", "backup.json", "backup.json.tmp")
    return [name for name, data in file_contents(root).items() if MARK.encode() in data or
            (data and not data.startswith(b"age-encryption.org/v1\n"[:len(data)]) and Path(name).name not in records and not name.startswith("events/"))]


def run_case(numbered: tuple[int, Case]) -> bool:
    number, case = numbered
    s = case.scenario
    place = s.base.parent / f"case_{s.job.flow}_{os.getpid()}_{number}"
    key = encryption.parse_private_key(s.key)
    shutil.copytree(s.base, place)
    (place / "temporary").mkdir()
    try:
        job = s.placed(place, number)
        before = file_contents(place)
        finished = strike(case, job, place / "temporary")

        def settled(final: bool) -> None:
            for name in filter(None, (job.folder, job.target if job.flow == "copy" else None)):
                folder = BackupFolder(Path(name))
                for backup_id in folder.backups():
                    assert check(folder, backup_id, key) == [], "something incomplete looks like a backup"
                assert unreadable(folder.root) == []
                if final:
                    left = [p for p in folder.root.rglob("*") if p.name.endswith((".tmp", ".partial"))]
                    assert not left, f"left behind: {left}"
            now = file_contents(place)
            changed = [name for name, data in before.items() if now.get(name) != data]
            assert not changed, f"changed or deleted: {changed}"
            assert not list((place / "temporary").iterdir()), "a temporary file was written"

        settled(False)
        if finished and job.flow in ("create", "verify"):
            events = BackupFolder(Path(job.folder)).events(job.backup_id if job.flow == "verify" else BackupFolder(Path(job.folder)).newest())
            assert events[-1].passed, "success was reported without a record"
        assert job.run() == [], "repeating the command does not succeed"
        settled(True)
        if job.flow == "create":
            newest = described(BackupFolder(Path(job.folder)), key)[-1]
            assert newest[2] and not newest[4] and len(newest[1]) == 3
        if job.flow == "copy":
            assert described(BackupFolder(Path(job.target)), key)[-1] == described(BackupFolder(Path(job.folder)), key)[-1]
        return finished
    except Exception as error:
        raise AssertionError(f"{s.job.flow}, {case.mode} at step {case.at} ({s.steps[case.at - 1]}): {type(error).__name__}: {error}") from error
    finally:
        shutil.rmtree(place, ignore_errors=True)


def strike(case: Case, job: Job, temporary: Path) -> bool:
    """Run the command with its fault and tell whether it claims to have succeeded."""
    expected = case.scenario.steps[case.at - 1]
    if case.mode in ("kill", "torn_write"):
        environment = os.environ | {"ENGINE_TEST_JOB": json.dumps(job.environment), "TEMP": str(temporary), "TMP": str(temporary)}
        done = subprocess.run([sys.executable, "-m", "tests.failure_injection.backup_faults", case.mode, str(case.at), job.as_json()], cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=90, env=environment)
        assert done.returncode == KILLED, f"the process was not killed: {done.stderr[-500:]}"
        assert done.stdout.splitlines()[-1] == f"struck {expected}", f"another step was hit: {done.stdout}"
        return False
    faults = BackupFaults(case.mode, case.at, case.persistent, job.resolved())
    try:
        problems = job.run(faults)
    except Exception:
        problems = ["raised"]
    assert faults.struck and faults.steps[case.at - 1] == expected, f"another step was hit: {faults.steps[-1]}"
    return not problems


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    """A system with one earlier backup and a batch that is not backed up yet."""
    base = tmp_path_factory.mktemp("failures")
    start = base / "start"
    with temporary_database() as name:
        system = make_system(name, base / "system")
        source = make_repository(base / "repository")
        source_before = file_contents(source)
        folder, keys = new_folder(start / "backups")
        target = BackupFolder.initialize(start / "target", "external", folder.public_keys)
        first = create(system, folder, source).backup_id
        import_csv(system, csv("third"), base)
        shutil.copytree(system.data_dir, start / "data")
        settings = {"db_name": name, "data_dir": str(start / "data"), "config_dir": str(system.config_dir)}
        job = Job("create", settings, str(folder.root), str(source), str(target.root), first)
        yield job, start, str(keys[0]), system
        assert file_contents(source) == source_before, "a backup changed the Git repository"


@pytest.fixture(scope="module")
def pool():
    with ProcessPoolExecutor(6) as workers:
        yield workers


@pytest.fixture(scope="module")
def scenarios(prepared, pool):
    job, start, key, _ = prepared
    flows = ("create", "copy", "verify")
    return dict(zip(flows, pool.map(learned, [Scenario(replace(job, flow=flow), start, key, (), ()) for flow in flows]), strict=True))


def sweep(cases: list[Case], pool: ProcessPoolExecutor) -> None:
    """Run cases in parallel and report every violation, not only the first."""
    assert cases
    futures = [pool.submit(run_case, numbered) for numbered in enumerate(cases, 1)]
    failures = [str(f.exception()) for f in futures if f.exception()]
    assert not failures, f"{len(failures)} of {len(cases)}:\n" + "\n".join(failures[:8])
    counts = Counter((c.scenario.job.flow, c.mode + (" (stays)" if c.persistent else ""), "finished" if f.result() else "repeated") for c, f in zip(cases, futures, strict=True))
    with (PROJECT_ROOT / "logs" / "failure_injection.jsonl").open("a", encoding="utf-8") as file:
        for (scenario, mode, outcome), n in sorted(counts.items()):
            file.write(json.dumps({"scenario": f"backup {scenario}", "fault": mode, "outcome": outcome, "cases": n}) + "\n")


@pytest.fixture
def chosen(request):
    """Return the steps to interrupt: one per distinct state, or all of them with --every-step (as in test_failures.py)."""
    def choose(s: Scenario, kind: str) -> list[int]:
        numbers = [at for at, step in enumerate(s.steps, 1) if step.startswith(kind)]
        if request.config.getoption("--every-step"):
            return numbers
        def matters(at: int) -> bool:
            is_first_of_its_kind = kind != "" and s.steps.index(s.steps[at - 1]) == at - 1
            return at == 1 or s.durable[at - 2] or s.steps[at - 2].startswith("program") or (is_first_of_its_kind and s.job.flow != "restore")
        numbers = [at for at in numbers if matters(at)]
        if s.job.flow != "restore":
            return numbers
        # A repeated restore starts from the beginning, whatever is left. A second step of the same kind adds nothing here.
        return list({s.steps[at - 1]: at for at in reversed(numbers)}.values())
    return choose


FAULTS = {"kill": [("kill", "", False)], "power": [("torn_write", "file: fsync", False)], "sql": [("disconnect", "sql", False), ("lose_reply", "sql", False)],
          "file": [("io_error", "file", False), ("io_error", "file", True), ("io_error", "stream", False)], "program": [("kill_program", "program", False)]}


def cases_of(scenario: Scenario, fault: str, chosen) -> list[Case]:
    return [Case(scenario, mode, at, persistent) for mode, kind, persistent in FAULTS[fault] for at in chosen(scenario, kind)]


def test_steps_cover_every_kind_of_operation(scenarios):
    """Guards the method: if the patches stopped seeing an operation, the sweeps would silently shrink."""
    steps = scenarios["create"].steps
    for expected in ("sql: SELECT pg_export_snapshot(), statement_timestamp(),", "program: pg_dump", "program: git", "file: mkdir", "file: create", "file: fsync", "file: rename", "file: open", "stream: write"):
        assert expected in steps, (expected, Counter(steps))
    assert steps.index("sql: SELECT pg_export_snapshot(), statement_timestamp(),") < steps.index("program: pg_dump") < len(steps) - steps[::-1].index("file: rename")
    assert "file: replace" in scenarios["copy"].steps
    for name, locks in (("create", 1), ("copy", 2)):  # a lock file is opened for writing too, but has no content to flush
        counts = Counter(scenarios[name].steps)
        assert counts["file: fsync"] == counts["file: create"] - locks > 5, f"{name}: a new file is not flushed: {counts}"


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("flow", ["create", "copy", "verify"])
def test_interrupted_command_leaves_a_good_state_and_can_be_repeated(scenarios, pool, chosen, flow, fault, prepared):
    before = main_system(prepared[3])
    cases = cases_of(scenarios[flow], fault, chosen)
    if not cases:
        assert flow != "create" and fault in ("sql", "program"), "copying and checking need neither the database nor another program"
        return
    sweep(cases, pool)
    assert main_system(prepared[3]) == before, "a backup changed the system it copies"


class TestRestore:
    """Needs the drill project, which only one test run can use at a time."""

    @pytest.fixture(scope="class")
    @classmethod
    def scenario(cls, prepared, pool, tmp_path_factory):
        job, start, key, _ = prepared
        with DrillEnvironment() as drill:
            base = tmp_path_factory.mktemp("restore") / "start"
            shutil.copytree(job.folder, base / "backups")
            s = drill.settings
            secrets = {f"db_{role}_password": getattr(s, f"db_{role}_password").get_secret_value() for role in ("admin", "owner", "app", "reader")}
            settings = {"db_name": s.db_name, "db_host": s.db_host, "db_port": s.db_port, "db_container": s.db_container, "data_dir": "restored"}
            restoring = Job("restore", settings, str(base / "backups"), backup_id=job.backup_id, environment=secrets | {"key": key})
            # Not in this process, where the tunnel starts programs of its own.
            for _ in range(2):  # only the first restore on a server creates the logins
                scenario = pool.submit(learned, Scenario(restoring, base, key, (), ())).result()
            yield scenario

    @pytest.mark.parametrize("fault", ["kill", "sql", "file", "program"])
    def test_interrupted_restore_can_be_repeated_and_never_claims_success(self, scenario, pool, chosen, fault, prepared):
        before = main_system(prepared[3])
        cases = cases_of(scenario, fault, chosen) or cases_of(scenario, fault, lambda s, kind: [at for at, step in enumerate(s.steps, 1) if step.startswith(kind)])
        sweep(cases, pool)
        assert main_system(prepared[3]) == before, "a restore changed the original"
