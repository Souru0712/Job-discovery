"""Measure the Bronze writer, the load, recovery and a whole import with synthetic adverts.

Run: python -m tests.performance.ingestion_benchmark bronze|load|recovery|import [largest number of records]
Prints one JSON line per measurement. Only "bronze" works without a database.
"""
from __future__ import annotations

import csv
import ctypes
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pyarrow.parquet as pq

from automation_engine.core.settings import PROJECT_ROOT, get_settings
from automation_engine.ingestion.csv_file import collect_csv
from automation_engine.processing.listings import (
    CSV_COLUMNS,
    NORMALIZER_VERSION,
    NormalizedRecord,
    normalize_batch,
    normalize_csv,
)
from automation_engine.storage import batches, bronze, silver
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.job_search import flows, ingest
from tools.schema_db import temporary_database

SOURCE = "csv:benchmark"
SIZES = (1_000, 10_000, 100_000)


def report(metric: str, value: float, unit: str, records: int, configuration: str, notes: str = "") -> None:
    print(json.dumps({"metric": metric, "value": round(value, 4), "unit": unit, "records": records, "configuration": configuration, "notes": notes}), flush=True)


def timed(action: Callable[[], object]) -> float:
    started = time.perf_counter()
    action()
    return time.perf_counter() - started


def median_time(repeats: int, action: Callable[[], object]) -> tuple[float, str]:
    """Time an action after one warm-up; return the median and the range as text."""
    times = [timed(action) for _ in range(repeats + 1)]
    return statistics.median(times[1:]), f"median of {repeats}; range {min(times[1:]):.3f} to {max(times[1:]):.3f}"


def write_csv(path: Path, count: int, changed: float = 0.0) -> Path:
    """Write synthetic adverts. Words are drawn at random, because repeated text would compress unrealistically well."""
    words = random.Random(1)
    vocabulary = ["".join(words.choices("abcdefghijklmnopqrstuvwxyz", k=words.randint(2, 11))) for _ in range(20_000)]
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(CSV_COLUMNS)
        for i in range(count):
            text = " ".join(words.choices(vocabulary, k=300))
            title = f"{'Senior ' if i < count * changed else ''}Engineer {i % 500}"
            writer.writerow([title, f"Company {i % 1000}", f"https://example.com/jobs/{i}", "", f"R-{i}", f"City {i % 300}, Texas, US; Remote", "full time", "remote",
                             100_000 + i % 50_000, 160_000 + i % 50_000, "USD", "year", "2026-12-01", text])
    return path


def metadata(records: int, payload) -> bronze.BatchMetadata:
    return bronze.BatchMetadata(uuid.uuid4(), SOURCE, 1, datetime.now(UTC), payload.sha256, payload.size_bytes, None, True, records)


def measure_bronze(sizes: list[int], folder: Path) -> None:
    for count in sizes:
        payload = collect_csv(write_csv(folder / "jobs.csv", count))
        repeats = 5 if count < 100_000 else 3
        written = []
        flushes, flush = [], os.fsync
        with patch.object(os, "fsync", lambda fd: flushes.append(timed(lambda: flush(fd)))):
            seconds, note = median_time(repeats, lambda: written.append(bronze.write(folder, metadata(count, payload), payload)))
        report("bronze_write_seconds", seconds, "s", count, "zstd, hash, fsync, rename", note)
        # Timed on its own, because comparing whole writes with and without it drowns in their variation.
        report("file_flush_seconds", statistics.median(flushes[1:]), "s", count, "fsync within the write", f"median of {repeats}; range {min(flushes[1:]):.3f} to {max(flushes[1:]):.3f}")
        file = written[-1]
        data = (folder / file.path).read_bytes()
        report("file_hash_seconds", *swap(median_time(repeats, lambda: bronze.hashlib.sha256(data).hexdigest()), "s", count, "SHA-256 of the file in memory"))
        report("storage_bytes_per_record", file.size_bytes / count, "bytes", count, "Bronze, zstd", f"CSV {payload.size_bytes / count:.0f} bytes per record")
        report("bronze_read_seconds", *swap(median_time(repeats, lambda: bronze.read(folder, file.path, file.sha256)), "s", count, "with hash check"))
        original = pq.write_table
        for compression in ("snappy", "none"):
            sizes_seen = []
            with patch.object(pq, "write_table", lambda table, sink, **_: original(table, sink, compression=compression)):
                seconds, note = median_time(repeats, lambda: sizes_seen.append(bronze.write(folder, metadata(count, payload), payload).size_bytes))
            report("bronze_write_seconds", seconds, "s", count, f"{compression}, hash, fsync, rename", note)
            report("storage_bytes_per_record", sizes_seen[-1] / count, "bytes", count, f"Bronze, {compression}")


def swap(measured: tuple[float, str], unit: str, records: int, configuration: str) -> tuple[float, str, int, str, str]:
    return measured[0], unit, records, configuration, measured[1]


def prepare(database: str):
    """Register an approved source in a temporary database."""
    settings = get_settings().model_copy(update={"db_name": database})
    with connect(settings, Role.APP) as conn:
        conn.execute(f"""INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES ('{SOURCE}', 'csv', false);
            INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
                SELECT job_source_id, 'Sample Person', current_date, 'synthetic', 'permitted', 'permitted', 'approved', 'benchmark', current_date + 90 FROM job_sources;
            UPDATE job_sources SET is_enabled = true;
            INSERT INTO pipeline_runs (flow_name, trigger_type, logical_date, code_version) VALUES ('benchmark', 'manual', current_date, 'benchmark')""")
    return settings


def load_row_by_row(conn, batch: batches.Batch, records: list[NormalizedRecord]) -> None:
    """The obvious alternative to silver.load for new adverts: a few statements per record in one transaction."""
    for record in records:
        x = record.listing
        company = conn.execute("INSERT INTO companies (name, normalized_name) VALUES (%s, %s) ON CONFLICT (normalized_name) DO UPDATE SET name = companies.name RETURNING company_id", (x.company_name, x.normalized_company)).fetchone()[0]
        job = conn.execute("INSERT INTO job_listings (company_id, title, normalized_title, first_seen_at) VALUES (%s, %s, %s, %s) RETURNING job_id", (company, x.title, x.normalized_title, batch.started_at)).fetchone()[0]
        advert = conn.execute("INSERT INTO source_listings (job_source_id, external_id, job_id, source_url, requisition_id, first_seen_at, last_seen_at) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING source_listing_id",
                              (batch.job_source_id, x.external_id, job, x.source_url, x.requisition_id, batch.started_at, batch.started_at)).fetchone()[0]
        snapshot = conn.execute("""INSERT INTO job_listing_snapshots (source_listing_id, batch_id, normalizer_version, bronze_record_id, change_type, observed_at, content_hash, title, company_name, locations, employment_type,
                workplace_type, salary_min, salary_max, salary_currency, salary_interval, salary_basis, posted_at, posted_at_basis, description_text)
            VALUES (%s, %s, %s, %s, 'new', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING snapshot_id""",
                                (advert, batch.batch_id, NORMALIZER_VERSION, record.bronze_record_id, batch.started_at, x.content_hash(), x.title, x.company_name, [p.raw_text for p in x.locations], x.employment_type,
                                 x.workplace_type, x.salary_min, x.salary_max, x.salary_currency, x.salary_interval, x.salary_basis, x.posted_at, x.posted_at_basis, x.description_text)).fetchone()[0]
        conn.execute("""UPDATE job_listings SET employment_type = %s, workplace_type = %s, salary_min = %s, salary_max = %s, salary_currency = %s, salary_interval = %s, salary_basis = %s, posted_at = %s, posted_at_basis = %s,
                primary_snapshot_id = %s WHERE job_id = %s""", (x.employment_type, x.workplace_type, x.salary_min, x.salary_max, x.salary_currency, x.salary_interval, x.salary_basis, x.posted_at, x.posted_at_basis, snapshot, job))
        conn.cursor().executemany("INSERT INTO job_locations (job_id, location_key, raw_text, city, region, country_code) VALUES (%s, %s, %s, %s, %s, %s)",
                                  [(job, p.location_key, p.raw_text, p.city, p.region, p.country_code) for p in x.locations])


def measure_load(sizes: list[int], folder: Path) -> None:
    with temporary_database() as template:
        prepare(template)
        for count in sizes:
            files = {name: write_csv(folder / f"{name}.csv", count, changed) for name, changed in {"new": 0.0, "changed": 0.1}.items()}
            records = {}
            for name, file in files.items():
                raw = [bronze.RawRecord(f"{name}:{i}", r.payload) for i, r in enumerate(collect_csv(file).records)]
                records[name], rejects = normalize_batch(raw, normalize_csv)
                assert not rejects
            times: dict[str, list[float]] = {"all new": [], "10% changed": [], "row by row, all new": []}
            for _ in range(3 if count < 100_000 else 1):
                with temporary_database(template=template) as database, connect(get_settings(), Role.APP, dbname=database, autocommit=True) as conn:
                    for label, name in (("all new", "new"), ("10% changed", "changed")):
                        times[label].append(timed_load(conn, lambda batch: silver.load(conn, batch, records[name], [])))
                    total = conn.execute("SELECT count(*), (SELECT count(*) FROM job_listing_snapshots) FROM job_listings").fetchone()
                    assert total == (count, count + count // 10), total
                if count <= 1_000:  # takes a minute per attempt at ten times the size
                    with temporary_database(template=template) as database, connect(get_settings(), Role.APP, dbname=database, autocommit=True) as conn:
                        times["row by row, all new"].append(timed_load(conn, lambda batch: load_row_by_row(conn, batch, records["new"])))
            for label, values in times.items():
                if values:
                    report("silver_load_seconds", statistics.median(values), "s", count, label, f"median of {len(values)}; range {min(values):.2f} to {max(values):.2f}")
                    report("ingestion_throughput", count / statistics.median(values), "records/s", count, label)


def timed_load(conn, load: Callable[[batches.Batch], object]) -> float:
    batch = batches.open_batch(conn, *conn.execute("SELECT max(run_id), min(job_source_id) FROM pipeline_runs, job_sources").fetchone(), attempt=conn.execute("SELECT count(*) + 1 FROM ingestion_batches").fetchone()[0])
    with conn.transaction():
        return timed(lambda: load(batch))


def measure_recovery(sizes: list[int], folder: Path) -> None:
    """A recovery that finds nothing to do, which is what every import pays for. Content is not read in that case."""
    for count in [size for size in sizes if size <= 10_000]:
        with temporary_database() as database:
            settings, root = prepare(database), folder / f"recovery{count}"
            with connect(settings, Role.APP) as conn:
                conn.execute("SET LOCAL synchronous_commit = off")
                conn.execute("""INSERT INTO ingestion_batches (batch_key, run_id, job_source_id, attempt, status, started_at, finished_at, recovered_at, payload_sha256, payload_bytes, is_complete, records_fetched, bronze_path, bronze_sha256)
                    SELECT key, run_id, job_source_id, 1, 'stored', at, now(), now(), repeat('0', 64), 1, true, 1, format('bronze/source_type=csv/dt=%%s/benchmark__%%s__0000000000000000.parquet', at::date, key), repeat('0', 64)
                    FROM (SELECT gen_random_uuid() AS key, now() + n * interval '1 minute' AS at FROM generate_series(1, %s) n) b, pipeline_runs, job_sources""", (count,))
                conn.execute("UPDATE ingestion_batches SET status = 'loaded', loaded_at = now(), records_accepted = 1, records_rejected = 0")
                paths = [Path(root, path) for (path,) in conn.execute("SELECT bronze_path FROM ingestion_batches")]
            for path in paths:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with ingest.pipeline_connection(settings) as conn:
                assert not flows.recover_batches(conn, root).problems
                seconds, note = median_time(5, lambda: flows.recover_batches(conn, root))
            report("recovery_scan_seconds", seconds, "s", count, "nothing to recover; records = number of Bronze files", note)


CHILD = """
import sys
from pathlib import Path
from automation_engine.core.settings import get_settings
from automation_engine.workflows.job_search import flows, ingest
from tests.performance.ingestion_benchmark import peak_memory_mb
before = peak_memory_mb()
with ingest.pipeline_connection(get_settings().model_copy(update={"db_name": sys.argv[1]})) as conn:
    flows.import_csv(conn, Path(sys.argv[2]), "csv:benchmark", Path(sys.argv[3]))
print(before, peak_memory_mb())
"""


def peak_memory_mb() -> float:
    """Return the highest working set of this process, from the Windows API."""
    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong)] + [(name, ctypes.c_size_t) for name in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
    counters = Counters(cb=ctypes.sizeof(Counters))
    ctypes.windll.kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    if not ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(ctypes.windll.kernel32.GetCurrentProcess()), ctypes.byref(counters), counters.cb):
        raise ctypes.WinError()
    return counters.PeakWorkingSetSize / 1024**2


def measure_import(sizes: list[int], folder: Path) -> None:
    """The whole flow as a user runs it, without interpreter startup, and its memory in a process of its own."""
    with temporary_database() as template:
        prepare(template)
        for count in sizes:
            file = write_csv(folder / "jobs.csv", count)
            with temporary_database(template=template) as database:
                settings, root = get_settings().model_copy(update={"db_name": database}), folder / f"import{count}"
                with ingest.pipeline_connection(settings) as conn:
                    started = time.perf_counter()
                    result = flows.import_csv(conn, root, SOURCE, file)
                    report("pipeline_duration_seconds", time.perf_counter() - started, "s", count, "import, all new", "one run")
                    assert result.loaded and result.loaded.counts.new == count
                    seconds, note = median_time(5, lambda: flows.import_csv(conn, root, SOURCE, file))
                    report("pipeline_duration_seconds", seconds, "s", count, "import, unchanged file", note)
            with temporary_database(template=template) as database:
                done = subprocess.run([sys.executable, "-c", CHILD, database, str(folder / f"memory{count}"), str(file)], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True)
                before, peak = map(float, done.stdout.split())
                report("peak_memory_mb", peak, "MB", count, "import, all new", f"{before:.0f} MB after starting; Python process only")


if __name__ == "__main__":
    part, limit = sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else SIZES[-1]
    with tempfile.TemporaryDirectory() as directory:
        {"bronze": measure_bronze, "load": measure_load, "recovery": measure_recovery, "import": measure_import}[part]([size for size in SIZES if size <= limit], Path(directory))
