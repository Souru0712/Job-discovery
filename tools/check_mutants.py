"""Break one safety rule at a time in a copy of the project and check that a test notices. A survivor is an untested rule."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from automation_engine.core.settings import PROJECT_ROOT, get_settings

INGEST, RECOVERY = "workflows/job_search/ingest.py", "workflows/job_search/recovery.py"
BRONZE, SILVER, LEDGER, BATCHES = "storage/bronze.py", "storage/silver.py", "monitoring/ledger.py", "storage/batches.py"
FAILURES, CASES, UNIT = "tests/failure_injection", "tests/integration/test_recovery.py", "tests/unit/test_bronze.py"


class Mutant(NamedTuple):
    rule: str
    file: str
    old: str
    new: str
    tests: tuple[str, ...]


# Without this, a test that fails for another reason would count as having caught something.
CONTROL = Mutant("nothing (control, must pass)", INGEST, "", "", (FAILURES, CASES, UNIT, "-k", "not arbitrary"))
MUTANTS = [
    Mutant("write under a temporary name first", BRONZE, 'final = finish(partial)\n    except', 'final = partial\n    except', (FAILURES, "-k", "steps_cover or torn or power")),
    Mutant("flush the file before renaming it", BRONZE, "            os.fsync(file.fileno())\n", "", (FAILURES, "-k", "steps_cover")),
    Mutant("check a partial file before using it", RECOVERY, "if partial and bronze.is_intact(partial):", "if partial:", (FAILURES, "-k", "power")),
    Mutant("finish a complete partial file", RECOVERY, "if partial and bronze.is_intact(partial):", "if False:", (CASES, "-k", "rename_lost")),
    Mutant("register a file whose batch still says running", RECOVERY, "if path := _complete(final, partial):", "if path := None:", (FAILURES, "-k", "killed_at_every")),
    Mutant("report a missing file", RECOVERY, "if final is None and not _complete(None, partial):", "if False:", (CASES, "-k", "lost_file")),
    Mutant("recreate batches the database forgot", RECOVERY, "for unknown in files.values():", "for unknown in list[list[FoundFile]]():", (CASES, "-k", "older_backup or empty_database")),
    Mutant("report files that belong to no batch", RECOVERY, "for path in foreign]", "for path in foreign[:0]]", (CASES, "-k", "unknown_files")),
    Mutant("report a file of a failed batch", RECOVERY, "elif final and batch.bronze_path is None:", "elif False:", (CASES, "-k", "lost_its_lock")),
    Mutant("remove the partial file of a failed batch", RECOVERY, "    if partial:\n        bronze.discard", "    if False:\n        bronze.discard", (FAILURES, "-k", "power or file_error")),
    Mutant("load what is stored", RECOVERY, "    _load_waiting(conn, root, run_id, report)\n    for", "    for", (FAILURES, "-k", "killed_at_every")),
    Mutant("close interrupted runs", LEDGER, "WHERE status = 'running' AND run_id <> %s\"\"\",\n        (current_run_id,),\n    ).rowcount", "WHERE status = 'running' AND run_id = -%s\"\"\",\n        (current_run_id,),\n    ).rowcount", (FAILURES, "-k", "killed_at_every")),
    Mutant("verify the hash before loading", BRONZE, "if hashlib.sha256(data).hexdigest() != sha256:", "if False:", (UNIT,)),
    Mutant("wait for earlier batches", INGEST, "    if waiting:", "    if False:", (CASES, "-k", "lost_file or holds_back")),
    Mutant("never load an older batch over a newer one", INGEST, "    if newer:", "    if False:", (CASES, "-k", "older_batch")),
    Mutant("refuse a clock that went back", INGEST, "if previous and batch.started_at <= previous[1]:", "if False:", (CASES, "-k", "clock")),
    Mutant("recognize an unchanged response", INGEST, "previous[0] == payload.sha256", "False", (CASES, "-k", "history_across")),
    Mutant("retry after a passing error", INGEST, "RETRY_DELAYS = (0.5, 2.0)", "RETRY_DELAYS: tuple[float, ...] = ()", (FAILURES, "-k", "file_error")),
    Mutant("one run at a time", INGEST, "SELECT pg_advisory_lock(", "SELECT pg_advisory_lock(pg_backend_pid(), ", (CASES, "-k", "one_run")),
    Mutant("notice a killed client", INGEST, "SET client_connection_check_interval = '1s'", "SET client_connection_check_interval = 0", (CASES, "-k", "long_statement")),
    Mutant("mark loaded in the transaction that loads", INGEST, "            batches.mark_loaded(conn, current.batch_id, loaded.accepted, loaded.rejected)\n", "        batches.mark_loaded(conn, current.batch_id, loaded.accepted, loaded.rejected)\n", (FAILURES, "-k", "killed_at_every")),
    Mutant("no refetch once the file is stored", BATCHES, "status IN ('stored', 'loaded') ORDER BY", "status IN ('loaded') ORDER BY", (CASES, "-k", "holds_back")),
    Mutant("snapshot only when something changed", SILVER, "WHEN previous_hash IS DISTINCT FROM content_hash THEN 'changed'", "ELSE 'changed'", (CASES, "-k", "history_across")),
    Mutant("remove locations that are gone", SILVER, "WHERE change_type = 'changed')\"", "WHERE false)\"", (CASES, "-k", "replaces_every_value")),
    Mutant("one transaction per load", INGEST, "        with conn.transaction():\n            current", "        if conn.execute('SET default_table_access_method = heap'):\n            current", (CASES, "-k", "history_across")),
]


def check(mutant: Mutant, base: Path, environment: dict[str, str]) -> tuple[bool, str]:
    """Run the named tests against a broken copy and tell whether one failed."""
    copy = base / mutant.rule.replace(" ", "_")
    for name in ("src", "tests", "tools", "migrations", "config"):
        shutil.copytree(PROJECT_ROOT / name, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(PROJECT_ROOT / "pyproject.toml", copy / "pyproject.toml")
    path = copy / "src/automation_engine" / mutant.file
    text = path.read_text(encoding="utf-8")
    if mutant is not CONTROL and text.count(mutant.old) != 1:
        raise RuntimeError(f"{mutant.rule}: the code to break was not found once in {mutant.file}")
    path.write_text(text.replace(mutant.old, mutant.new) if mutant.old else text, encoding="utf-8")
    result = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *mutant.tests], cwd=copy, capture_output=True, text=True, encoding="utf-8",
                            env=environment | {"PYTHONPATH": os.pathsep.join([str(copy / "src"), str(copy), environment.get("PYTHONPATH", "")])})
    lines = [line for line in result.stdout.splitlines() if line.startswith(("FAILED tests", "ERROR tests"))]
    if result.returncode not in (0, 1):
        raise RuntimeError(f"{mutant.rule}: pytest ended with {result.returncode}\n{result.stdout[-1500:]}{result.stderr[-500:]}")
    return result.returncode == 1, lines[0].split(" - ")[0].split("::")[-1] if lines else ""


def main() -> int:
    """Check every mutant, or those whose rule contains the first argument."""
    settings = get_settings()
    # The copies have no .env, so the values travel in the environment of the child processes only.
    secrets = {f"ENGINE_{name.upper()}": value.get_secret_value() for name in ("db_admin_password", "db_owner_password", "db_app_password", "db_reader_password") if (value := getattr(settings, name))}
    environment = os.environ | secrets | {"ENGINE_DB_HOST": settings.db_host, "ENGINE_DB_PORT": str(settings.db_port)}
    chosen = [m for m in MUTANTS if len(sys.argv) < 2 or sys.argv[1] in m.rule]
    started, survivors = time.perf_counter(), 0
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder, ThreadPoolExecutor(4) as pool:
        control = pool.submit(check, CONTROL, Path(folder), environment)
        for mutant, (caught, by) in zip(chosen, pool.map(lambda m: check(m, Path(folder), environment), chosen), strict=True):
            survivors += not caught
            print(f"{'caught  ' if caught else 'SURVIVED'} {mutant.rule:<50} {by}", flush=True)
        failed, by = control.result()
    if failed:
        print(f"The unchanged copy fails too, so the results above prove nothing: {by}")
        return 1
    print(f"control passed; {len(chosen) - survivors} of {len(chosen)} broken rules caught in {time.perf_counter() - started:.0f} s")
    return int(survivors > 0)


if __name__ == "__main__":
    raise SystemExit(main())
