"""Measure backups with synthetic adverts, this project's own Git history and throwaway keys.

Run: python -m tests.performance.backup_benchmark dump|create|files|drill [largest number of records or files]
Prints one JSON line per measurement. "drill" starts and removes the Docker project automation-engine-drill.
"""
from __future__ import annotations

import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from automation_engine.core import encryption
from automation_engine.core.settings import PROJECT_ROOT
from automation_engine.storage import database_copy
from automation_engine.storage.backup_folder import BackupFolder
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.backup import create as create_module
from automation_engine.workflows.backup.copy import copy
from automation_engine.workflows.backup.create import create
from automation_engine.workflows.backup.verify import check
from automation_engine.workflows.job_search import flows, ingest
from tests.backup_sample import new_folder
from tests.performance.ingestion_benchmark import SOURCE, median_time, prepare, report, timed, write_csv
from tools.restore_drill import run_drill
from tools.schema_db import temporary_database

SIZES = (1_000, 10_000, 50_000)
CHILD = """
import sys
from pathlib import Path
from automation_engine.core.settings import get_settings
from automation_engine.storage.backup_folder import BackupFolder
from automation_engine.workflows.backup.create import create
from tests.performance.ingestion_benchmark import peak_memory_mb
before = peak_memory_mb()
create(get_settings().model_copy(update={"db_name": sys.argv[1], "data_dir": Path(sys.argv[2]), "config_dir": Path(sys.argv[2])}), BackupFolder(Path(sys.argv[3])))
print(before, peak_memory_mb())
"""


@contextmanager
def system(count: int, folder: Path):
    """A temporary database and Bronze folder with one import of synthetic adverts."""
    with temporary_database() as database:
        base = folder / f"system{count}"
        settings = prepare(database).model_copy(update={"data_dir": base / "data", "config_dir": base / "config"})
        settings.data_dir.mkdir(parents=True)
        with ingest.pipeline_connection(settings) as conn:
            assert flows.import_csv(conn, settings.data_dir, SOURCE, write_csv(folder / "jobs.csv", count)).loaded
        yield settings


def megabytes(root: Path) -> float:
    return sum(path.stat().st_size for path in root.rglob("*") if path.is_file()) / 1e6


class Nowhere(BytesIO):
    """Counts and forgets."""

    size = 0

    def write(self, data) -> int:
        self.size += len(data)
        return len(data)


def measure_dump(sizes: list[int], folder: Path) -> None:
    """What encryption and compression add to pg_dump. Nothing is written, so the disk does not hide the difference."""
    public = [encryption.new_key_file()[0] for _ in range(2)]
    for count in sizes:
        with system(count, folder) as settings, connect(settings, Role.OWNER) as conn:
            snapshot, _, _ = database_copy.freeze(conn)
            for compression in ("zstd", "gzip", "none"):
                for encrypted in (False, True) if compression == "zstd" else (False,):
                    target = Nowhere()

                    def run(compression=compression, encrypted=encrypted, target=target) -> None:
                        target.size = 0
                        command = ["docker", "exec", settings.db_container, "pg_dump", "-U", Role.OWNER, "-d", settings.db_name, "-Fc", f"--compress={compression}", f"--snapshot={snapshot}"]
                        with database_copy.program(command, "pg_dump") as stream:
                            if encrypted:
                                encryption.encrypt(stream, target, public)
                            else:
                                while data := stream.read(65536):
                                    target.write(data)

                    seconds, note = median_time(3, run)
                    name = f"pg_dump, {compression}{', encrypted' if encrypted else ''}"
                    report("database_dump_seconds", seconds, "s", count, name, note)
                    report("backup_size_mb", target.size / 1e6, "MB", count, name)


def measure_create(sizes: list[int], folder: Path) -> None:
    original, held = ingest.pipeline_connection, []

    @contextmanager
    def watched(settings):
        with original(settings) as conn:
            started = time.perf_counter()
            yield conn
        held.append(time.perf_counter() - started)

    for count in sizes:
        with system(count, folder) as settings:
            firsts, seconds_, verifies, keyed, copies, again = [], [], [], [], [], []
            held.clear()
            for attempt in range(3):
                backups, keys = new_folder(folder / f"backups{count}_{attempt}")
                target = BackupFolder.initialize(folder / f"copy{count}_{attempt}", "local", backups.public_keys)
                with patch.object(create_module.ingest, "pipeline_connection", watched):
                    firsts.append(timed(lambda b=backups: create(settings, b)))
                    seconds_.append(timed(lambda b=backups: create(settings, b)))
                backup_id = backups.newest()
                verifies.append(timed(lambda b=backups, i=backup_id: check(b, i)))
                keyed.append(timed(lambda b=backups, i=backup_id, k=keys[0]: check(b, i, k)))
                assert check(backups, backup_id, keys[1]) == []
                copies.append(timed(lambda b=backups, t=target, i=backup_id: copy(b, t, i)))
                again.append(timed(lambda b=backups, t=target, i=backup_id: copy(b, t, i)))
            for metric, values, configuration in (
                    ("backup_seconds", firsts, "create, empty folder"), ("backup_seconds", seconds_, "create, Bronze already in the folder"),
                    ("backup_verify_seconds", verifies, "hashes only, without a key"), ("backup_verify_seconds", keyed, "with a key"),
                    ("backup_copy_seconds", copies, "to another folder on the same disk"), ("backup_copy_seconds", again, "repeated, nothing to copy"),
                    ("backup_lock_seconds", held, "imports wait during this time")):
                report(metric, statistics.median(values), "s", count, configuration, f"median of {len(values)}; range {min(values):.3f} to {max(values):.3f}")
            report("backup_size_mb", megabytes(backups.root / "backups") / 2, "MB", count, "one backup without Bronze")
            report("backup_size_mb", megabytes(backups.root / "bronze"), "MB", count, "Bronze, shared by all backups", f"{megabytes(settings.data_dir):.1f} MB before encryption")
            memory, _ = new_folder(folder / f"memory{count}")
            done = subprocess.run([sys.executable, "-c", CHILD, settings.db_name, str(settings.data_dir), str(memory.root)], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True)
            before, peak = map(float, done.stdout.split()[-2:])
            report("peak_memory_mb", peak, "MB", count, "backup create", f"{before:.0f} MB after starting; Python process only")


def measure_files(sizes: list[int], folder: Path) -> None:
    """Many small Bronze files, which is what a year of daily imports from many boards leaves."""
    for count in sizes:
        with system(1_000, folder / f"for{count}") as settings:
            day = next(settings.data_dir.rglob("*.parquet")).parent
            contents = [f"synthetic {number} ".encode() * 1_000 for number in range(count)]
            entries = [(f"bronze/{day.parent.name}/{day.name}/file{number}.parquet", encryption.hashlib.sha256(data).hexdigest()) for number, data in enumerate(contents)]
            for (path, _), data in zip(entries, contents, strict=True):
                (settings.data_dir / path).write_bytes(data)
            backups, _ = new_folder(folder / f"files{count}")
            # Windows is slow when a new file is opened for the first time after it was written.
            for configuration in ("all new", "all known, first read after writing", "all known, read before"):
                part = create_module._BronzeCopy(settings.data_dir, backups, [], [])
                seconds = timed(lambda part=part: [part._keep(path, sha256, is_referenced=False) for path, sha256 in entries])
                assert len(part.entries) == count
                report("bronze_backup_seconds", seconds, "s", count, configuration, f"records = files of {len(contents[0]) / 1000:.0f} KB; one run")


def measure_drill(sizes: list[int], folder: Path) -> None:
    for count in sizes:
        with system(count, folder) as settings:
            backups, keys = new_folder(folder / f"drill{count}")
            backup_id = create(settings, backups).backup_id
            for attempt in (1, 2):
                result = run_drill(settings, backups, backup_id, keys[0])
                assert result.problems == [], result.problems
                report("restore_drill_seconds", result.recovery_seconds, "s", count, f"isolated restore, run {attempt}", "; ".join(f"{name} {value}" for name, value in result.durations.seconds.items()))


if __name__ == "__main__":
    part = sys.argv[1]
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else SIZES[-1]
    available = (1_000, 5_000) if part == "files" else SIZES
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        for size in available:
            (Path(directory) / f"for{size}").mkdir()
        {"dump": measure_dump, "create": measure_create, "files": measure_files, "drill": measure_drill}[part]([size for size in available if size <= limit], Path(directory))
