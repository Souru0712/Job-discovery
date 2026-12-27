"""Break one safety rule at a time in a copy of the project and check that a test notices. A survivor is an untested rule.

No mutant touches what decides which Docker resources or folders are deleted: a broken clean-up could harm other projects.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from typing import NamedTuple

from automation_engine.core.settings import PROJECT_ROOT, get_settings

INGEST, RECOVERY = "workflows/job_search/ingest.py", "workflows/job_search/recovery.py"
BRONZE, SILVER, LEDGER, BATCHES = "storage/bronze.py", "storage/silver.py", "monitoring/ledger.py", "storage/batches.py"
FAILURES, CASES, UNIT = "tests/failure_injection/test_failures.py", "tests/integration/test_recovery.py", "tests/unit/test_bronze.py"

ENCRYPTION, FOLDER, COPY_OF_DB, GIT = "core/encryption.py", "storage/backup_folder.py", "storage/database_copy.py", "storage/repository.py"
FINGERPRINT, MANIFEST, CREATE = "storage/fingerprint.py", "workflows/backup/manifest.py", "workflows/backup/create.py"
VERIFY, COPY, RESTORE = "workflows/backup/verify.py", "workflows/backup/copy.py", "workflows/backup/restore.py"
DRILL_FILE = "../../compose.drill.yaml"
BACKUP, DRILL, INTERRUPTED = "tests/integration/test_backup.py", "tests/integration/test_restore_drill.py", "tests/failure_injection/test_backup_failures.py"
STREAMS, RECORDS, SEARCH = "tests/unit/test_encryption.py", "tests/unit/test_backup_folder.py", "tests/unit/test_secret_search.py"


class Mutant(NamedTuple):
    rule: str
    file: str
    old: str
    new: str
    tests: tuple[str, ...]


# Without these, a test that fails for another reason would count as having caught something.
CONTROLS = [
    Mutant("nothing (control)", INGEST, "", "", (FAILURES, CASES, UNIT, "-k", "not arbitrary")),
    Mutant("backup: nothing (control)", CREATE, "", "", (BACKUP, STREAMS, RECORDS, SEARCH, INTERRUPTED, "-k", "not TestRestore and not copy-kill")),
    Mutant("backup: nothing (control of the drill)", CREATE, "", "", (DRILL,)),
]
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

    Mutant("backup: notice a write error that pyrage hides", ENCRYPTION, "    if original := reader.error or writer.error:", "    if failure and (original := reader.error or writer.error):", (STREAMS,)),
    Mutant("backup: give a backup its name last", FOLDER, 'Draft(final.with_name(f"{backup_id}.partial"), self', "Draft(final, self", (INTERRUPTED, "-k", "create-kill")),
    Mutant("backup: flush every file", FOLDER, "        os.fsync(file.fileno())\n    return digests", "    return digests", (INTERRUPTED, "-k", "steps_cover")),
    Mutant("backup: remove what was interrupted", FOLDER, "            self._remove_leftovers()\n", "", (INTERRUPTED, "-k", "create-kill")),
    Mutant("backup: one command at a time per folder", FOLDER, "msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)", "pass", (RECORDS,)),
    Mutant("backup: notice a changed record", FOLDER, "    if not intact:", "    if False:", (RECORDS,)),
    Mutant("backup: an index cannot name files elsewhere", FOLDER, "any(not _is_valid_name(file.name) for file in files)", "False", (RECORDS,)),
    Mutant("backup: a shared file has the expected content", FOLDER, "            if content.sha256 != sha256:", "            if False:", (RECORDS,)),
    Mutant("backup: a shared file is still intact", FOLDER, 'digest.sha256.startswith(match["stored"])', "True", (BACKUP, "-k", "damaged_shared")),
    Mutant("backup: notice that pg_dump failed", COPY_OF_DB, "        if code:\n", "        if False:\n", (BACKUP, "-k", "ends_early")),
    Mutant("backup: dump the frozen state", COPY_OF_DB, '"--compress=zstd", f"--snapshot={snapshot}"]', '"--compress=zstd"]', (BACKUP, "-k", "changes_during or wrong_container")),
    Mutant("backup: drop values from error texts", COPY_OF_DB, 'return line[: match.start()] + "..."', "return line", (BACKUP, "-k", "quoted")),
    Mutant("backup: search Git for passwords", GIT, "_has_secret(history.stdout, secrets)", "_has_secret(history.stdout, [])", (BACKUP, "-k", "secret_stops")),
    Mutant("backup: search across blocks", GIT, "window[-_OVERLAP:]", 'b""', (SEARCH,)),
    Mutant("backup: search every branch", GIT, '_HISTORY = ("--branches", "--tags", "HEAD")', '_HISTORY = ("HEAD",)', (BACKUP, "-k", "secret_stops")),
    Mutant("backup: take the state between two imports", CREATE, "with ingest.pipeline_connection(settings):", "if True:", (BACKUP, "-k", "running_import")),
    Mutant("backup: name lost files", CREATE, "if not is_kept and batch.status", "if False and batch.status", (BACKUP, "-k", "lost_file")),
    Mutant("backup: keep files without a batch", CREATE, "for path in sorted(unknown):", "for path in sorted(unknown)[:0]:", (BACKUP, "-k", "without_a_batch")),
    Mutant("backup: read a new backup again", CREATE, "problems = verify(folder, backup_id)", "problems: list[str] = []", (BACKUP, "-k", "read_again")),
    Mutant("backup: compare hashes", VERIFY, "if (found.size, found.sha256) != (expected.size, expected.sha256):", "if False:", (BACKUP, "-k", "every_damage")),
    Mutant("backup: compare contents with the manifest", VERIFY, "        if found != sha256:", "        if False:", (BACKUP, "-k", "key_check")),
    Mutant("backup: manifest and index name the same files", MANIFEST, "needed | {MANIFEST} != index.keys()", "False", (BACKUP, "-k", "key_check")),
    Mutant("backup: the newest result is last", FOLDER, "at = max(at, newest + timedelta(microseconds=1))", "pass", (RECORDS, "-k", "newest_result")),
    Mutant("backup: a manifest cannot write elsewhere", MANIFEST, "if not _BRONZE_PATH.fullmatch(entry.path) or", "if", (RECORDS,)),
    Mutant("backup: do not copy damage", COPY, "if (copied.size, copied.sha256) != (expected.size, expected.sha256):", "if False:", (BACKUP, "-k", "every_damage")),
    Mutant("backup: repair a damaged copy", COPY, "target.intact_shared_file([file.name]) != file", "not target.path(backup_id, file.name).exists()", (BACKUP, "-k", "copy_is_complete")),
    Mutant("backup: read a copy again", COPY, "problems = verify(target, backup_id)", "problems: list[str] = []", (BACKUP, "-k", "read_again")),
    Mutant("backup: restore only into the drill", RESTORE, "    require_isolated(settings)\n    with durations", "    with durations", (DRILL, "-k", "checks_its_target")),
    Mutant("backup: recognize the server of the drill", RESTORE, "    if row != (DRILL_PROJECT,):", "    if False:", (DRILL, "-k", "accepted_as_target")),
    Mutant("backup: check hashes before a restore", RESTORE, "if problems := check(folder, backup_id):", "if problems := list[str]():", (DRILL, "-k", "damaged_backup")),
    Mutant("backup: check the restored configuration", RESTORE, '            if part.startswith("configuration/"):', "            if False:", (DRILL, "-k", "configuration")),
    Mutant("backup: restore everything or nothing", COPY_OF_DB, '"--exit-on-error", "--single-transaction"]', '"--exit-on-error"]', (DRILL, "-k", "fails_inside")),
    Mutant("backup: compare rows", RESTORE, "    problems += fingerprint.differences(manifest.table_contents(), found.tables)\n", "", (DRILL, "-k", "every_difference")),
    Mutant("backup: compare contents of rows", FINGERPRINT, "        elif expected[name] != found[name]:", "        elif False:", (DRILL, "-k", "every_difference")),
    Mutant("backup: compare rules and privileges", RESTORE, "    if found.schema_sha256 != manifest.schema_sha256:", "    if False:", (DRILL, "-k", "every_difference")),
    Mutant("backup: compare the numbering", RESTORE, "problems = fingerprint.numbering_problems(conn)", "problems: list[str] = []", (DRILL, "-k", "numbering_check")),
    Mutant("backup: the drill has no way out", DRILL_FILE, "internal: true", "internal: false", (DRILL, "-k", "cannot_reach")),
    Mutant("backup: the drill has an init process", DRILL_FILE, "init: true", "init: false", (DRILL, "-k", "killed_helper")),
]
ONE_DRILL = Lock()  # there can be only one drill environment at a time


def check(mutant: Mutant, base: Path, environment: dict[str, str]) -> tuple[bool, str]:
    """Run the named tests against a broken copy and tell whether one failed."""
    copy = base / mutant.rule.replace(" ", "_").replace(":", "")
    for name in ("src", "tests", "tools", "migrations", "config"):
        shutil.copytree(PROJECT_ROOT / name, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("pyproject.toml", "compose.yaml", "compose.drill.yaml", "compose.backup-test.yaml"):
        shutil.copyfile(PROJECT_ROOT / name, copy / name)
    (copy / "logs").mkdir()
    path = copy / "src/automation_engine" / mutant.file
    text = path.read_text(encoding="utf-8")
    if mutant.old and text.count(mutant.old) != 1:
        raise RuntimeError(f"{mutant.rule}: the code to break was not found once in {mutant.file}")
    path.write_text(text.replace(mutant.old, mutant.new) if mutant.old else text, encoding="utf-8")
    with ONE_DRILL if DRILL in mutant.tests else nullcontext():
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
    # Only the controls that belong to the chosen mutants.
    controls = [c for c in CONTROLS if any((DRILL in c.tests, "backup:" in c.rule) == (DRILL in m.tests, "backup:" in m.rule) for m in chosen)]
    started, survivors, failed = time.perf_counter(), 0, []
    with TemporaryDirectory(ignore_cleanup_errors=True) as folder, ThreadPoolExecutor(4) as pool:
        # Those that need the drill wait for each other, so they come last and do not block the rest.
        ordered = sorted([*controls, *chosen], key=lambda m: DRILL in m.tests)
        for mutant, (caught, by) in zip(ordered, pool.map(lambda m: check(m, Path(folder), environment), ordered), strict=True):
            if mutant in controls:
                failed += [by] if caught else []
                print(f"{'FAILED  ' if caught else 'passed  '} {mutant.rule:<55} {by}", flush=True)
                continue
            survivors += not caught
            print(f"{'caught  ' if caught else 'SURVIVED'} {mutant.rule:<55} {by}", flush=True)
    if failed:
        print(f"The unchanged copy fails too, so the results above prove nothing: {', '.join(failed)}")
        return 1
    print(f"{len(controls)} control(s) passed; {len(chosen) - survivors} of {len(chosen)} broken rules caught in {time.perf_counter() - started:.0f} s")
    return int(survivors > 0)


if __name__ == "__main__":
    raise SystemExit(main())
