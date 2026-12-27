"""Recovery cases that a killed process alone does not produce: restored databases, lost files, lapsed approvals, stuck batches."""
from __future__ import annotations

import csv
import io
import shutil
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from hypothesis import HealthCheck, given
from hypothesis import settings as hypothesis_settings
from hypothesis import strategies as st

from automation_engine.core.errors import EngineError
from automation_engine.core.settings import PROJECT_ROOT
from automation_engine.processing.listings import CSV_COLUMNS
from automation_engine.storage import batches, bronze
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.job_search import flows, ingest, recovery
from tools.schema_db import temporary_database

HEADER = "title,company,url\n"
SOURCES = ("csv:manual", "csv:other")


def approve(conn: psycopg.Connection, days: int = 90, decision: str = "approved") -> None:
    conn.execute("""INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
        SELECT job_source_id, 'Sample Person', current_date - 30, 'sample data', 'permitted', 'permitted', %s, 'test', current_date + %s::int FROM job_sources""", (decision, days))


class Engine:
    """One database and one Bronze folder, used the way the command line uses them."""

    def __init__(self, settings, database: str, root: Path) -> None:
        self.settings, self.root = settings.model_copy(update={"db_name": database}), root

    def add_sources(self) -> None:
        with connect(self.settings, Role.APP) as conn:
            conn.cursor().executemany("INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES (%s, 'csv', false)", [(key,) for key in SOURCES])
            approve(conn)
            conn.execute("UPDATE job_sources SET is_enabled = true")

    def write(self, *titles: str) -> Path:
        path = self.root / "jobs.csv"
        self.root.mkdir(exist_ok=True)
        path.write_text(HEADER + "".join(f"{title},Sample Co,https://example.com/{number}\n" for number, title in enumerate(titles, 1)), encoding="utf-8")
        return path

    def load(self, *titles: str, source: str = SOURCES[0]) -> flows.ImportResult:
        with ingest.pipeline_connection(self.settings) as conn:
            return flows.import_csv(conn, self.root, source, self.write(*titles))

    def recover(self) -> recovery.RecoveryReport:
        with ingest.pipeline_connection(self.settings) as conn:
            return flows.recover_batches(conn, self.root)

    def verify(self) -> list[str]:
        with ingest.pipeline_connection(self.settings) as conn:
            return recovery.verify(conn, self.root)[1]

    def rows(self, query: str, *args: object) -> list[tuple]:
        with connect(self.settings, Role.APP) as conn:
            return conn.execute(query, args).fetchall()

    def titles(self) -> list[str]:
        return [title for (title,) in self.rows("SELECT title FROM job_listings ORDER BY title")]

    def history(self) -> list[tuple]:
        """Everything a restore must bring back, without ids and load times."""
        return self.rows("""SELECT l.external_id, l.first_seen_at, l.last_seen_at, j.title, j.first_seen_at, s.change_type, s.observed_at, s.content_hash, s.bronze_record_id, b.batch_key, b.started_at, b.attempt, b.bronze_sha256
            FROM source_listings l JOIN job_listings j USING (job_id) JOIN job_listing_snapshots s USING (source_listing_id) JOIN ingestion_batches b USING (batch_id) ORDER BY 1, 7""")

    def only_file(self) -> Path:
        return next(self.root.rglob("*.parquet"))


@pytest.fixture(scope="module")
def template(settings):
    """A migrated database with two approved sources. Tests get copies, because they commit."""
    with temporary_database() as name:
        Engine(settings, name, Path()).add_sources()
        yield name


@pytest.fixture
def engine(settings, template, tmp_path):
    with temporary_database(template=template) as name:
        yield Engine(settings, name, tmp_path / "data")


# --- restored databases --------------------------------------------------------------

def test_database_restored_from_an_older_backup_catches_up_from_bronze(engine):
    engine.load("A1", "B1")
    with temporary_database(template=engine.settings.db_name) as older:
        engine.load("A2", "B1")
        engine.load("A3", "B1", "C1")
        restored = Engine(engine.settings, older, engine.root)
        assert restored.titles() == ["A1", "B1"]
        report = restored.recover()
        assert (report.recreated, report.loaded, report.problems) == (2, 2, [])
        assert restored.titles() == engine.titles() == ["A3", "B1", "C1"]
        assert restored.history() == engine.history()
        assert not restored.recover().did_something and restored.verify() == []


def test_empty_database_is_rebuilt_from_bronze_alone(engine, template):
    engine.load("A1", "B1")
    engine.load("A2")
    engine.load("X1", source=SOURCES[1])
    with temporary_database(template=template) as empty:
        rebuilt = Engine(engine.settings, empty, engine.root)
        assert rebuilt.recover().problems == []
        assert rebuilt.history() == engine.history()
        assert rebuilt.titles() == engine.titles()


def test_file_of_an_unregistered_source_is_reported_and_kept(engine, settings):
    engine.load("A1")
    with temporary_database() as unprepared:
        stranger = Engine(settings, unprepared, engine.root)
        problems = stranger.recover().problems
        assert len(problems) == 1 and "not registered" in problems[0]
        stranger.add_sources()
        assert stranger.recover().recreated == 1
        assert stranger.titles() == ["A1"]


def test_recreating_a_batch_needs_an_approval_that_covers_it(engine, settings):
    """The approval in force at collection counts, even if it lapsed since; a lost one is replaced by the current one."""
    engine.load("A1")
    with temporary_database() as name:
        other = Engine(settings, name, engine.root)
        with connect(other.settings, Role.APP) as conn:
            conn.execute("INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES ('csv:manual', 'csv', false)")
        assert "no approved assessment covers it" in other.recover().problems[0]
        with connect(other.settings, Role.APP) as conn:
            approve(conn)
        report = other.recover()  # the source is still disabled, which only matters for new collections
        assert (report.recreated, report.problems) == (1, [])


# --- lost and foreign files ----------------------------------------------------------

@pytest.mark.parametrize("damage", ["missing", "changed"])
def test_lost_file_of_a_stored_batch_is_reported_until_restored_or_given_up(engine, damage, monkeypatch):
    with monkeypatch.context() as patched:  # stop between storing and loading
        patched.setattr(ingest, "load", lambda *args: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            engine.load("A1")
    path, backup = engine.only_file(), engine.root / "backup"
    shutil.copyfile(path, backup)
    path.unlink() if damage == "missing" else path.write_bytes(b"damaged")

    for _ in range(2):
        problems = engine.recover().problems
        assert any("Restore it from a backup" in problem for problem in problems)
    assert engine.rows("SELECT status FROM ingestion_batches") == [("stored",)]
    # A later import is kept, but must not overtake the batch that is stuck.
    with pytest.raises(EngineError, match="earlier batch"):
        engine.load("A2")
    assert engine.titles() == []

    with temporary_database(template=engine.settings.db_name) as copy:
        abandoned = Engine(engine.settings, copy, engine.root)
        with ingest.pipeline_connection(abandoned.settings) as conn:
            batches.abandon(conn, conn.execute("SELECT batch_key FROM ingestion_batches ORDER BY batch_id LIMIT 1").fetchone()[0], "lost")
        assert abandoned.recover().loaded == 1
        assert abandoned.titles() == ["A2"]

    path.unlink(missing_ok=True)
    shutil.copyfile(backup, path)
    report = engine.recover()
    assert (report.loaded, report.problems) == (2, [])
    assert engine.titles() == ["A2"]
    assert engine.rows("SELECT change_type, title FROM job_listing_snapshots ORDER BY snapshot_id") == [("new", "A1"), ("changed", "A2")]


def test_lost_file_of_a_loaded_batch_is_reported_by_recovery_and_damage_by_verify(engine):
    engine.load("A1")
    path = engine.only_file()
    data = path.read_bytes()
    path.write_bytes(data[:-1])
    assert any("changed or damaged" in problem for problem in engine.verify())
    path.unlink()
    assert any("missing" in problem for problem in engine.recover().problems)
    path.write_bytes(data)
    assert engine.recover().problems == [] and engine.verify() == []


def test_rename_lost_in_a_power_failure_is_repeated(engine):
    """The database can be ahead of the folder, because Windows may write the new name to disk later."""
    engine.load("A1")
    path = engine.only_file()
    path.rename(path.with_name(path.name + ".tmp"))
    assert engine.recover().problems == []
    assert path.exists() and engine.verify() == []


def test_unknown_files_are_reported_and_never_deleted(engine):
    engine.load("A1")
    folder = engine.only_file().parent
    strangers = [folder / "notes.parquet", folder / f"manual__{'0' * 8}-0000-4000-8000-{'0' * 12}__{'0' * 16}.parquet.tmp"]
    for stranger in strangers:
        stranger.write_bytes(b"?")
    assert len(engine.recover().problems) == 2
    assert all(stranger.exists() for stranger in strangers)


# --- order, isolation, permission ----------------------------------------------------

def test_older_batch_never_overwrites_a_newer_one(engine):
    """Should the order ever be broken from outside, loading refuses instead of going back in time."""
    engine.load("A1")
    engine.load("A2")
    with temporary_database(template=engine.settings.db_name) as name, connect(engine.settings, Role.OWNER, dbname=name) as conn:
        conn.execute("ALTER TABLE ingestion_batches DISABLE TRIGGER trg_ingestion_batches_guard")
        conn.execute("UPDATE ingestion_batches SET status = 'stored', loaded_at = NULL WHERE batch_id = 1")
        conn.commit()
        report = Engine(engine.settings, name, engine.root).recover()
        assert "newer batch" in report.problems[0]
        assert conn.execute("SELECT title FROM job_listings").fetchall() == [("A2",)]


def test_failing_load_holds_back_its_own_source_only(engine, monkeypatch):
    original = ingest.normalize_batch

    def broken_for_poison(records, normalize):
        if any(record.payload["title"] == "Poison" for record in records):
            raise KeyError("a bug in a parser")
        return original(records, normalize)

    monkeypatch.setattr(ingest, "normalize_batch", broken_for_poison)
    with pytest.raises(KeyError):
        engine.load("Poison")
    again = engine.load("Poison")  # what is stored already is not collected twice, and the problem is still reported
    assert again.loaded is None and len(again.recovered.problems) == 1
    assert engine.rows("SELECT status, count(*) FROM ingestion_batches GROUP BY 1 ORDER BY 1") == [("not_modified", 1), ("stored", 1)]
    with pytest.raises(EngineError, match="earlier batch"):
        engine.load("Good")
    assert engine.load("Other", source=SOURCES[1]).loaded.counts.new == 1
    assert engine.titles() == ["Other"]
    assert engine.rows("SELECT DISTINCT error_class FROM pipeline_tasks WHERE task_name = 'load' AND status = 'failed' ORDER BY 1") == [("EngineError",), ("KeyError",)]

    monkeypatch.setattr(ingest, "normalize_batch", original)  # the parser is fixed
    report = engine.recover()
    assert (report.loaded, report.problems) == (2, [])
    assert engine.titles() == ["Good", "Other"]


def test_only_one_run_at_a_time(engine, monkeypatch):
    monkeypatch.setattr(ingest, "LOCK_WAIT_SECONDS", 1)
    with ingest.pipeline_connection(engine.settings), pytest.raises(EngineError, match="Another import or recovery"):
        engine.recover()
    assert engine.recover().problems == []


def test_lock_of_a_killed_process_is_released_during_a_long_statement(engine):
    """Without the connection check, PostgreSQL finishes the statement first, here for longer than the next run waits."""
    script = """
import sys
from automation_engine.core.settings import get_settings
from automation_engine.workflows.job_search import ingest
with ingest.pipeline_connection(get_settings().model_copy(update={"db_name": sys.argv[1]})) as conn:
    print("ready", flush=True)
    conn.execute("SELECT count(*) FROM generate_series(1, 60000000) a WHERE a % 7 = 3")
"""
    process = subprocess.Popen([sys.executable, "-c", script, engine.settings.db_name], cwd=PROJECT_ROOT, stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline() == "ready\n"
    process.kill()
    process.communicate()
    assert engine.recover().problems == []


@pytest.mark.parametrize("change,reason", [("UPDATE job_sources SET is_enabled = false", "disabled"), ("lapse", "approval lapsed"), ("reject", "rejected")])
def test_collection_stops_without_permission_but_stored_data_still_loads(engine, change, reason, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(ingest, "load", lambda *args: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            engine.load("A1")
    with connect(engine.settings, Role.APP) as conn:
        if change == "lapse":
            approve(conn, days=0)
        elif change == "reject":
            approve(conn, decision="rejected")
        else:
            conn.execute(change)
    with pytest.raises(EngineError, match=reason):
        engine.load("A2")
    assert engine.titles() == ["A1"]  # loaded by the recovery at the start of that run
    assert engine.rows("SELECT count(*) FROM ingestion_batches") == [(1,)]
    with connect(engine.settings, Role.APP) as conn, pytest.raises(psycopg.errors.CheckViolation):  # the database refuses it too
        conn.execute("INSERT INTO ingestion_batches (run_id, job_source_id) SELECT max(run_id), min(job_source_id) FROM pipeline_runs, job_sources")


def test_run_that_lost_its_lock_cannot_register_its_file(engine, monkeypatch):
    """The connection breaks while the process lives, and another run recovers meanwhile. The late file is kept and reported."""
    original = bronze.write

    def slow_write(*args):
        with connect(engine.settings, Role.ADMIN, dbname="postgres", autocommit=True) as admin:
            admin.execute("SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE datname = %s", (engine.settings.db_name,))
        assert engine.recover().failed == 1
        return original(*args)

    with monkeypatch.context() as patched:
        patched.setattr(bronze, "write", slow_write)
        with pytest.raises(psycopg.OperationalError):
            engine.load("A1")
    assert "its data is not loaded" in engine.recover().problems[0]
    result = engine.load("A1")
    assert result.loaded.counts.new == 1 and len(result.recovered.problems) == 1
    next(p for p in engine.root.rglob("*.parquet") if p.name in result.recovered.problems[0]).unlink()
    assert engine.recover().problems == [] and engine.verify() == [] and engine.titles() == ["A1"]


def test_clock_that_went_back_does_not_create_an_older_batch(engine):
    engine.load("A1")
    with connect(engine.settings, Role.OWNER) as conn:
        conn.execute("ALTER TABLE ingestion_batches DISABLE TRIGGER trg_ingestion_batches_guard")
        conn.execute("UPDATE ingestion_batches SET started_at = now() + interval '1 hour'")
    with pytest.raises(EngineError, match="clock is behind"):
        engine.load("A2")
    assert engine.rows("SELECT status, count(*) FROM ingestion_batches GROUP BY 1 ORDER BY 1") == [("failed", 1), ("loaded", 1)]


# --- content -------------------------------------------------------------------------

def test_history_across_imports(engine):
    assert engine.load("A1", "B1").loaded.counts.new == 2
    assert engine.load("A1", "B1").loaded is None
    counts = engine.load("A2", "B1", "C1").loaded.counts
    assert (counts.new, counts.changed, counts.unchanged) == (1, 1, 1)
    engine.load("A1", "B1")  # back to an earlier content is a change again, and C missing from the file means nothing
    assert engine.rows("""SELECT s.title, s.change_type FROM job_listing_snapshots s JOIN source_listings USING (source_listing_id)
        WHERE source_url LIKE '%%/1' ORDER BY s.observed_at""") == [("A1", "new"), ("A2", "changed"), ("A1", "changed")]
    assert engine.titles() == ["A1", "B1", "C1"]
    assert engine.rows("SELECT count(*) FROM source_listings WHERE closed_at IS NOT NULL") == [(0,)]
    assert engine.rows("SELECT count(*) FROM job_listings j JOIN job_listing_snapshots s ON s.snapshot_id = j.primary_snapshot_id AND s.title = j.title") == [(3,)]


def test_changed_advert_replaces_every_value(engine):
    """The failure tests compare two runs of the same code, so what a load must write is spelled out here."""
    header = "title,company,url,locations,employment_type,workplace_type,salary_min,salary_max,salary_currency,salary_interval,posted_at,requisition_id,description\n"
    before = 'Engineer,Sample Co,https://example.com/1,"Austin, Texas, US; Remote",contract,hybrid,50,60,EUR,hour,2026-01-02,R-1,Old text\n'
    after = 'Senior Engineer,Other Co,https://example.com/1,"Dallas, Texas, US",full_time,remote,100000,120000,USD,year,2026-02-03,R-2,New text\n'
    path = engine.write()
    current = """SELECT j.title, c.name, l.requisition_id, j.employment_type, j.workplace_type, j.salary_min::int, j.salary_max::int, j.salary_currency, j.salary_interval,
            j.posted_at::date::text, s.description_text, (SELECT array_agg(raw_text ORDER BY raw_text) FROM job_locations WHERE job_id = j.job_id)
        FROM job_listings j JOIN companies c USING (company_id) JOIN source_listings l USING (job_id) JOIN job_listing_snapshots s ON s.snapshot_id = j.primary_snapshot_id"""
    old = ("Engineer", "Sample Co", "R-1", "contract", "hybrid", 50, 60, "EUR", "hour", "2026-01-02", "Old text", ["Austin, Texas, US", "Remote"])
    new = ("Senior Engineer", "Other Co", "R-2", "full_time", "remote", 100000, 120000, "USD", "year", "2026-02-03", "New text", ["Dallas, Texas, US"])
    for text, expected in ((before, old), (after, new)):
        path.write_text(header + text, encoding="utf-8")
        with ingest.pipeline_connection(engine.settings) as conn:
            flows.import_csv(conn, engine.root, SOURCES[0], path)
        assert engine.rows(current) == [expected]
    assert engine.rows("SELECT title, locations, description_text FROM job_listing_snapshots ORDER BY snapshot_id") == [
        ("Engineer", ["Austin, Texas, US", "Remote"], "Old text"), ("Senior Engineer", ["Dallas, Texas, US"], "New text")]


def test_run_ledger_counts_every_record(engine):
    path = engine.write("A1", "", "C1")
    with ingest.pipeline_connection(engine.settings) as conn:
        result = flows.import_csv(conn, engine.root, SOURCES[0], path)
    assert [r.error_message for r in result.loaded.rejects] == ["title: required"]
    assert engine.rows("SELECT task_name, status, rows_in, rows_out, rows_rejected FROM pipeline_tasks ORDER BY task_id") == [
        ("recover", "succeeded", None, None, None), ("store", "succeeded", 3, 3, None), ("load", "succeeded", 3, 2, 1)]
    assert engine.rows("SELECT records_fetched, records_accepted, records_rejected FROM ingestion_batches") == [(3, 2, 1)]


# Values near the edges of the format, so that random rows get past the first check.
CELLS = {
    "title": st.sampled_from(["Engineer", "\ufdfa" * 111, "\U0001f600" * 499, "x" * 500]) | st.text(max_size=30),
    "company": st.sampled_from(["Sample Co", "\ufdfa" * 60, "İ" * 300]) | st.text(max_size=30),
    "url": st.sampled_from(["https://example.com/", "https://EXAMPLE.com/%00?a=\u00a0", "https://xn--/" + "y" * 1900]) | st.integers().map(lambda n: f"https://example.com/{n}"),
    "external_id": st.just("") | st.text(max_size=5) | st.just("\U0001f600" * 300),
    "locations": st.lists(st.sampled_from(["Austin, Texas, US", "Remote", "\ufdfa" * 50, "a, b, ZZ", "\\N", "{NULL}"]) | st.text(max_size=20), max_size=4).map("; ".join),
    "employment_type": st.sampled_from(["", "contract", "Full time"]), "workplace_type": st.sampled_from(["", "remote"]),
    "salary_min": st.sampled_from(["", "0", "0.01"]), "salary_max": st.sampled_from(["", "9999999999.99", "480769230.76", "5"]),
    "salary_currency": st.sampled_from(["USD", ""]), "salary_interval": st.sampled_from(["hour", "year", ""]),
    "posted_at": st.sampled_from(["", "0001-01-01", "9999-12-31", "2026-02-29"]), "requisition_id": st.text(max_size=5), "description": st.text(max_size=50) | st.sampled_from(["\\.", "\\", "\t\n"]),
}
ROW = st.fixed_dictionaries({name: CELLS[name].map(lambda text: text.encode("utf-8", "ignore").decode()) for name in CSV_COLUMNS})


@hypothesis_settings(max_examples=40, deadline=None, suppress_health_check=list(HealthCheck))
@given(st.lists(ROW, min_size=1, max_size=6))
def test_no_row_can_block_its_batch(engine, rows):
    """Whatever passes validation must fit the database. Otherwise one record would stop every later import."""
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, CSV_COLUMNS)
    writer.writeheader()
    writer.writerows(rows)
    path = engine.root / "fuzz.csv"
    engine.root.mkdir(exist_ok=True)
    path.write_bytes(text.getvalue().encode())
    with ingest.pipeline_connection(engine.settings) as conn:
        result = flows.import_csv(conn, engine.root, SOURCES[0], path)
    if result.loaded:
        counts = result.loaded.counts
        assert counts.accepted + counts.rejected == len(bronze.read(engine.root, *engine.rows("SELECT bronze_path, bronze_sha256 FROM ingestion_batches WHERE status = 'loaded' ORDER BY batch_id DESC LIMIT 1")[0])[1])
