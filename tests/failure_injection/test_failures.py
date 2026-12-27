"""Interrupt imports and recoveries at every step, and prove that nothing is lost, duplicated or reported wrongly.

Each case works on its own copy of the database and of the Bronze folder. The result must equal that of an uninterrupted run.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from automation_engine.core.settings import PROJECT_ROOT, get_settings
from automation_engine.ingestion.csv_file import collect_csv
from automation_engine.storage import bronze
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.job_search import ingest, recovery
from tests.failure_injection.faults import KILLED, SOURCE, Faults, run_flow
from tools.schema_db import temporary_database

HEADER = "title,company,url,locations,salary_min,salary_max,salary_currency,salary_interval,description\n"
FIRST = HEADER + """Data Engineer,Sample Co,https://example.com/1,"Austin, Texas, US; Remote",100000,120000,USD,year,First text
Analyst,Sample Co Inc.,https://example.com/2,,,,,,
Platform Engineer,Example Ltd,https://example.com/3,Remote,50,60,EUR,hour,"Multi
line, quoted"
,Broken GmbH,https://example.com/4,,,,,,
"""
# One advert changed, one unchanged, one gone from the file, one new, one still broken.
SECOND = HEADER + """Senior Data Engineer,Sample Co,https://example.com/1,"Dallas, Texas, US",130000,150000,USD,year,First text
Analyst,Sample Co Inc.,https://example.com/2,,,,,,
Data Scientist,New Company,https://example.com/5,Remote,,,,,New text
,Broken GmbH,https://example.com/4,,,,,,
"""
THIRD = HEADER + "Lead Data Engineer,Sample Co,https://example.com/1,,,,,,Third text\n"

CONTENT = {  # what must be equal whatever happened on the way; ids and times may differ
    "adverts": """SELECT l.external_id, l.source_url, l.closed_at IS NULL, j.title, j.normalized_title, c.normalized_name, j.salary_min, j.salary_max_annual, p.content_hash,
            (SELECT array_agg(location_key ORDER BY location_key) FROM job_locations WHERE job_id = j.job_id),
            (SELECT array_agg(change_type || ':' || content_hash ORDER BY s.observed_at, s.snapshot_id) FROM job_listing_snapshots s WHERE s.source_listing_id = l.source_listing_id)
        FROM source_listings l JOIN job_listings j USING (job_id) JOIN companies c USING (company_id) LEFT JOIN job_listing_snapshots p ON p.snapshot_id = j.primary_snapshot_id ORDER BY 1""",
    "totals": """SELECT (SELECT count(*) FROM companies), (SELECT count(*) FROM job_listings), (SELECT count(*) FROM source_listings),
            (SELECT count(*) FROM job_listing_snapshots), (SELECT count(*) FROM job_locations), (SELECT count(*) FROM ingestion_rejects)""",
    "loaded batches": """SELECT payload_sha256, count(*), sum(records_fetched), sum(records_accepted), sum(records_rejected)
        FROM ingestion_batches WHERE status = 'loaded' GROUP BY 1 ORDER BY 1""",
    "rejects": "SELECT payload_sha256, split_part(bronze_record_id, ':', 2), r.error_message FROM ingestion_rejects r JOIN ingestion_batches USING (batch_id) ORDER BY 1, 2",
}
UNSETTLED = """SELECT 'batch ' || status FROM ingestion_batches WHERE status IN ('running', 'stored')
    UNION ALL SELECT 'run' FROM pipeline_runs WHERE status = 'running' UNION ALL SELECT 'task' FROM pipeline_tasks WHERE status = 'running'"""
DATA_TABLES = ("companies", "job_listings", "source_listings", "job_listing_snapshots", "job_locations", "ingestion_rejects", "ingestion_batches")


def query(database: str, statements) -> list:
    with connect(get_settings(), Role.OWNER, dbname=database) as conn:
        return [conn.execute(s).fetchall() for s in statements]


def content(database: str) -> dict:
    return dict(zip(CONTENT, query(database, CONTENT.values()), strict=True))


def everything(database: str) -> list:
    return query(database, [f"SELECT * FROM {table} t ORDER BY t::text" for table in DATA_TABLES])


@dataclass(frozen=True)
class Scenario:
    """A prepared database and Bronze folder, the flow to interrupt, and the state it must lead to."""

    name: str
    flow: str
    database: str
    root: Path
    file: Path
    expected: dict
    steps: list[str]
    durable: list[bool]


@dataclass(frozen=True)
class Case:
    scenario: Scenario
    mode: str
    at: int
    persistent: bool = False


def run_case(case: Case) -> dict:
    """Interrupt, recover, repeat, and compare. Returns what happened; any violation raises."""
    s = case.scenario
    settings = get_settings()
    with temporary_database(template=s.database) as database:
        work = s.root.parent / f"case_{database}"
        shutil.copytree(s.root, work / "data")
        root, file = work / "data", work / "jobs.csv"
        shutil.copyfile(s.file, file)
        try:
            finished = strike(case, database, root, file)
            if finished:
                assert content(database) == s.expected, "the run reported success without its data"

            # A leftover of a batch that was recorded as failed does not count: the run said so, and the import is repeated.
            failed = {key for (key,) in query(database, ["SELECT batch_key FROM ingestion_batches WHERE status = 'failed'"])[0]}
            safe = s.flow == "recover" or collect_csv(file).sha256 in {payload_hash(f.path) for f in bronze.scan(root)[0] if f.batch_key not in failed}
            if safe:  # the response is in Bronze, so the source must not be needed any more
                hidden = file.rename(work / "hidden.csv")
                first = run_flow("recover", database, root, file)
                hidden.rename(file)
            else:
                first = run_flow("import", database, root, file).recovered
            assert first.problems == [], first.problems
            assert content(database) == s.expected, "recovery did not lead to the state of an uninterrupted run"
            assert query(database, [UNSETTLED]) == [[]], "something is still unsettled"

            before = everything(database)
            for _ in range(2):
                again = run_flow("recover", database, root, file)
                assert not again.did_something and again.problems == []
            assert everything(database) == before, "repeating recovery changed data"
            if s.flow == "import":
                assert run_flow("import", database, root, file).loaded is None
                assert content(database) == s.expected, "importing again changed data"

            assert not list(root.rglob("*.tmp")), "a partial file is left"
            with ingest.pipeline_connection(settings.model_copy(update={"db_name": database})) as conn:
                checked, problems = recovery.verify(conn, root)
            assert problems == [] and checked == len(list(root.rglob("*.parquet")))
            return {"finished": finished, "safe": safe, "recovered": first}
        except Exception as error:
            raise AssertionError(f"{s.name}, {case.mode} at step {case.at} ({s.steps[case.at - 1]}): {error}") from error
        finally:
            shutil.rmtree(work, ignore_errors=True)


def payload_hash(path: Path) -> str | None:
    """Hash of the response a file holds, or None when it cannot be read."""
    return bronze.describe(path.parents[3], path)[0].payload_sha256 if bronze.is_intact(path) else None


def strike(case: Case, database: str, root: Path, file: Path) -> bool:
    """Run the flow with its fault and tell whether it claims to have finished."""
    s = case.scenario
    if case.mode in ("kill", "torn_write"):
        done = subprocess.run([sys.executable, "-m", "tests.failure_injection.faults", case.mode, str(case.at), s.flow, database, str(root), str(file)],
                              cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=60)
        assert done.returncode == KILLED, f"the process was not killed: {done.stderr[-500:]}"
        assert done.stdout.splitlines()[-1] == f"struck {s.steps[case.at - 1]}", f"another step was hit: {done.stdout}"
        return False
    faults = Faults(case.mode, case.at, case.persistent)
    ingest.time.sleep = lambda seconds: None  # this process only runs cases; the waiting itself is not under test
    try:
        result = run_flow(s.flow, database, root, file, faults)
    except Exception:
        result = None
    assert faults.struck and faults.steps[case.at - 1] == s.steps[case.at - 1], f"another step was hit: {faults.steps[-1]}"
    return result is not None and not (getattr(result, "problems", None) or getattr(getattr(result, "recovered", None), "problems", None))


APPROVED_SOURCE = f"""
INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES ('{SOURCE}', 'csv', false);
INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
    SELECT job_source_id, 'Sample Person', current_date, 'sample data', 'permitted', 'permitted', 'approved', 'test', current_date + 90 FROM job_sources;
UPDATE job_sources SET is_enabled = true;"""


@pytest.fixture(scope="module")
def scenarios(tmp_path_factory):
    """Prepare the three starting points once; every case copies one of them."""
    base = tmp_path_factory.mktemp("failures")
    files = {}
    for name, text in {"first": FIRST, "second": SECOND, "third": THIRD}.items():
        files[name] = base / f"{name}.csv"
        files[name].write_text(text, encoding="utf-8")

    def finish(name: str, flow: str, template: str, root: Path, file: Path) -> Scenario:
        """Run without a fault to learn the steps and the expected result."""
        with temporary_database(template=template) as database:
            work = base / f"reference_{name}"
            shutil.copytree(root, work)
            counting = Faults("nothing")
            result = run_flow(flow, database, work, file, counting)
            assert (result.recovered if flow == "import" else result).problems == []
            return Scenario(name, flow, template, root, file, content(database), counting.steps, counting.durable)

    with temporary_database() as empty:
        with connect(get_settings(), Role.APP, dbname=empty) as conn:
            conn.execute(APPROVED_SOURCE)
        roots = {name: base / name for name in ("empty", "loaded", "messy", "partial")}
        roots["empty"].mkdir()
        with temporary_database(template=empty) as loaded:
            run_flow("import", loaded, roots["loaded"], files["first"])
            with temporary_database(template=loaded) as newer, temporary_database(template=loaded) as messy:
                # A restored backup: the database knows only the first import, but the file of the second exists.
                newer_root = base / "newer"
                shutil.copytree(roots["loaded"], newer_root)
                run_flow("import", newer, newer_root, files["second"])
                # On top of that, a third import was killed right after its file got its final name.
                shutil.copytree(roots["loaded"], roots["messy"])
                rename = next(i for i, step in enumerate(steps_of(loaded, roots["loaded"], files["third"], base), 1) if step == "file: rename")
                subprocess.run([sys.executable, "-m", "tests.failure_injection.faults", "kill", str(rename + 1), "import", messy, str(roots["messy"]), str(files["third"])], cwd=PROJECT_ROOT, timeout=60)
                shutil.copytree(newer_root, roots["messy"], dirs_exist_ok=True)
                # The same moment, but both files were not renamed yet.
                shutil.copytree(roots["messy"], roots["partial"])
                known = {path.name for path in roots["loaded"].rglob("*.parquet")}
                for path in [path for path in roots["partial"].rglob("*.parquet") if path.name not in known]:
                    path.rename(path.with_name(path.name + ".tmp"))
                yield {
                    "first import": finish("first import", "import", empty, roots["empty"], files["first"]),
                    "update": finish("update", "import", loaded, roots["loaded"], files["second"]),
                    "recovery": finish("recovery", "recover", messy, roots["messy"], files["third"]),
                    "recovery of partial files": finish("recovery of partial files", "recover", messy, roots["partial"], files["third"]),
                }


def steps_of(template: str, root: Path, file: Path, base: Path) -> list[str]:
    with temporary_database(template=template) as database:
        work = base / f"steps_{database}"
        shutil.copytree(root, work)
        counting = Faults("nothing")
        run_flow("import", database, work, file, counting)
        return counting.steps


@pytest.fixture(scope="module")
def pool():
    with ProcessPoolExecutor(6) as workers:
        yield workers


def sweep(cases: list[Case], pool: ProcessPoolExecutor) -> list[dict]:
    """Run cases in parallel and report every violation, not only the first."""
    futures = [pool.submit(run_case, case) for case in cases]
    failures = [str(f.exception()) for f in futures if f.exception()]
    assert not failures, "\n".join(failures)
    results = [f.result() for f in futures]
    counts = Counter((c.scenario.name, c.mode + (" (stays)" if c.persistent else ""), "finished" if r["finished"] else "recovered from Bronze" if r["safe"] else "imported again")
                     for c, r in zip(cases, results, strict=True))
    out = PROJECT_ROOT / "logs" / "failure_injection.jsonl"
    out.parent.mkdir(exist_ok=True)
    with out.open("a", encoding="utf-8") as file:
        for (scenario, mode, outcome), n in sorted(counts.items()):
            file.write(json.dumps({"scenario": scenario, "fault": mode, "outcome": outcome, "cases": n}) + "\n")
    return results


NAMES = ("first import", "update", "recovery", "recovery of partial files")
MOST_VARIED = ("update", "recovery of partial files")  # these pass through all code that the other two do


@pytest.fixture(params=NAMES)
def scenario(request, scenarios) -> Scenario:
    if request.param not in MOST_VARIED and not request.config.getoption("--every-step"):
        pytest.skip("only with --every-step")
    return scenarios[request.param]


@pytest.fixture
def chosen(request):
    """Return the steps to interrupt. By default one per distinct state; with --every-step, all of them.

    A step that changes nothing durable leaves the same state behind as the one before it. That holds for reading, and for
    every statement inside a transaction except its commit.
    """
    def choose(s: Scenario, kind: str) -> list[int]:
        def matters(at: int) -> bool:
            return at == 1 or s.durable[at - 2] or (kind == "sql" and s.durable[at - 1])
        numbers = [at for at, step in enumerate(s.steps, 1) if step.startswith(kind)]
        return numbers if request.config.getoption("--every-step") else [at for at in numbers if matters(at)]
    return choose


def test_steps_cover_every_durable_operation(scenarios):
    """Guards the method itself: if the patches stopped seeing an operation, the sweeps would silently shrink."""
    steps = scenarios["update"].steps
    for expected in ("file: read", "sql: INSERT INTO ingestion_batches", "file: mkdir", "file: create", "file: fsync", "file: rename",
                     "sql: UPDATE ingestion_batches SET", "sql: copy row", "sql: INSERT INTO job_listing_snapshots", "sql: commit"):
        assert expected in steps, expected
    order = [steps.index("sql: INSERT INTO ingestion_batches"), steps.index("file: fsync"), steps.index("file: rename"), len(steps) - steps[::-1].index("sql: commit")]
    assert order == sorted(order)


def test_process_killed_at_every_step(scenario, pool, chosen):
    results = sweep([Case(scenario, "kill", at) for at in chosen(scenario, "")], pool)
    assert {r["safe"] for r in results} == ({True} if scenario.flow == "recover" else {True, False})


def test_process_killed_at_arbitrary_moments(scenarios, request):
    """Checks the method of the sweeps: a real kill by the clock, at moments no patch chose, during a larger import."""
    s = scenarios["first import"]
    moments = 20 if request.config.getoption("--every-step") else 6
    with temporary_database(template=s.database) as reference, TemporaryDirectory() as folder:
        file = Path(folder, "large.csv")
        file.write_text(HEADER + "".join(f"Engineer {i},Company {i % 97},https://example.com/{i},Remote,,,,,{'text ' * 50}\n" for i in range(3000)), encoding="utf-8")

        def start(database: str, root: Path) -> subprocess.Popen:
            process = subprocess.Popen([sys.executable, "-m", "tests.failure_injection.faults", "nothing", "0", "import", database, str(root), str(file)], cwd=PROJECT_ROOT, stdout=subprocess.PIPE, text=True)
            assert process.stdout.readline() == "ready\n"
            return process

        process, started = start(reference, Path(folder, "reference")), time.perf_counter()
        assert process.wait(60) == 0
        duration, expected, found = time.perf_counter() - started, content(reference), set()
        for part in range(moments):
            with temporary_database(template=s.database) as database:
                root = Path(folder, f"case{part}")
                process = start(database, root)
                time.sleep(duration * (part + 0.5) / moments)
                process.kill()
                process.wait()
                process.stdout.close()
                found.add(str(query(database, ["SELECT status FROM ingestion_batches"])[0]))
                run_flow("recover", database, root, file)
                run_flow("import", database, root, file)
                assert content(database) == expected, f"killed after {part}/{moments} of the run"
                assert query(database, [UNSETTLED]) == [[]] and not list(root.rglob("*.tmp"))
        assert len(found) > 1, f"every kill hit the same state: {found}"


def test_power_lost_while_writing_the_file(scenarios, pool):
    s = scenarios["update"]
    results = sweep([Case(s, "torn_write", s.steps.index("file: fsync") + 1)], pool)
    assert [r["safe"] for r in results] == [False]


@pytest.mark.parametrize("mode", ["disconnect", "lose_reply"])
def test_database_connection_lost_at_every_statement(scenario, pool, chosen, mode):
    sweep([Case(scenario, mode, at) for at in chosen(scenario, "sql")], pool)


def test_file_error_at_every_file_operation(scenario, pool):
    """Once: the retry or the next recovery must repair it. Persistent: every later file operation fails too, then the cause goes away."""
    at = [i for i, step in enumerate(scenario.steps, 1) if step.startswith("file")]
    results = sweep([Case(scenario, "io_error", i, persistent) for i in at for persistent in (False, True)], pool)
    if scenario.flow == "import":
        assert any(r["finished"] for r in results)
