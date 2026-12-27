"""Run each third-party library on the job it was approved for (ADR-010), on this machine and in the locked versions.

These tests prove the tools work here. The features that will use them belong to later phases.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path

import duckdb
import httpx
import openpyxl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from rapidfuzz import fuzz

from automation_engine.core.settings import PROJECT_ROOT

QUIET = {"DO_NOT_TRACK": "1", "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "PREFECT_SERVER_ANALYTICS_ENABLED": "false"}


def test_installed_versions_match_the_lock_file():
    lock = (PROJECT_ROOT / "requirements.lock").read_text(encoding="utf-8")
    for line in lock.splitlines():
        if "==" in line and not line.startswith((" ", "#")):
            name, pinned = line.split(" ")[0].split("==")
            assert version(name) == pinned, name


# --- httpx: conditional requests, rate limits, timeouts ---------------------------------

class Board(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            time.sleep(1)
        if self.path == "/limited":
            self.send_response(429)
            self.send_header("Retry-After", "2")
            self.end_headers()
        elif self.headers.get("If-None-Match") == '"v1"':
            self.send_response(304)
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header("ETag", '"v1"')
            self.end_headers()
            self.wfile.write('{"jobs": [{"id": 1, "title": "Ingénieur données"}]}'.encode())

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def client():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Board)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", timeout=0.3, trust_env=False) as c:
        yield c
    server.shutdown()


def test_httpx_conditional_get_rate_limit_and_timeout(client):
    first = client.get("/")
    assert first.json()["jobs"][0]["title"] == "Ingénieur données"
    second = client.get("/", headers={"If-None-Match": first.headers["ETag"]})
    assert (second.status_code, second.content) == (304, b"")
    limited = client.get("/limited")
    assert (limited.status_code, limited.headers["Retry-After"]) == (429, "2")
    with pytest.raises(httpx.ReadTimeout):
        client.get("/slow")


# --- PyArrow and DuckDB: the properties the Bronze recovery protocol relies on (ADR-011) --

def write_bronze(folder: Path, records: list[dict]) -> tuple[Path, str]:
    key = str(uuid.uuid4())
    table = pa.table({"bronze_record_id": [f"{key}:{i}" for i in range(len(records))],
                      "payload_json": [json.dumps(r, ensure_ascii=False) for r in records]})
    table = table.replace_schema_metadata({"batch_key": key, "source_key": "greenhouse:sample", "records": str(len(records))})
    final = folder / f"sample__{key}.parquet"
    partial = final.with_suffix(".tmp")
    pq.write_table(table, partial, compression="zstd")
    os.replace(partial, final)
    return final, key


def test_a_bronze_file_alone_identifies_its_batch(tmp_path):
    path, key = write_bronze(tmp_path, [{"id": 1, "title": "Ingénieur données"}, {"id": 2, "title": "数据工程师"}])
    file = pq.read_metadata(path)
    assert file.metadata[b"batch_key"].decode() == key and file.num_rows == int(file.metadata[b"records"]) == 2
    assert file.row_group(0).column(1).compression == "ZSTD"
    assert list(tmp_path.glob("*.tmp")) == []
    titles = duckdb.sql(f"SELECT payload_json->>'title' FROM read_parquet('{path.as_posix()}') ORDER BY bronze_record_id").fetchall()
    assert titles == [("Ingénieur données",), ("数据工程师",)]


def test_an_interrupted_write_and_a_damaged_file_are_detectable(tmp_path):
    path, _ = write_bronze(tmp_path, [{"id": i, "text": "x" * 50} for i in range(500)])
    original = hashlib.sha256(path.read_bytes()).hexdigest()
    path.write_bytes(path.read_bytes()[:-20])
    assert hashlib.sha256(path.read_bytes()).hexdigest() != original
    with pytest.raises(pa.ArrowInvalid):
        pq.read_metadata(path)


# --- openpyxl: untrusted text must not become a formula ----------------------------------

def test_openpyxl_keeps_formula_like_text_as_text(tmp_path):
    book = openpyxl.Workbook()
    cell = book.active.cell(1, 1)
    cell.value, cell.data_type = '=HYPERLINK("http://example.com")', "s"
    book.save(tmp_path / "out.xlsx")
    loaded = openpyxl.load_workbook(tmp_path / "out.xlsx").active.cell(1, 1)
    assert (loaded.data_type, loaded.value) == ("s", '=HYPERLINK("http://example.com")')


# --- RapidFuzz: ranking similar titles ----------------------------------------------------

def test_rapidfuzz_ranks_the_same_title_above_a_different_one():
    same = fuzz.token_sort_ratio("senior data engineer", "data engineer senior")
    different = fuzz.token_sort_ratio("senior data engineer", "account executive")
    assert same == 100 and different < 60


# --- dbt on DuckDB: build and test a model over Parquet, then publish Parquet --------------

def run_dbt(project: Path) -> subprocess.CompletedProcess:
    return subprocess.run([str(Path(sys.executable).with_name("dbt")), "build", "--project-dir", str(project), "--profiles-dir", str(project)],
                          env={**os.environ, **QUIET}, capture_output=True, text=True, encoding="utf-8", timeout=120)


def test_dbt_builds_tests_and_publishes_parquet(tmp_path):
    pq.write_table(pa.table({"job_id": [1, 2, 3], "category": ["data_engineer", "data_engineer", "data_analyst"]}), tmp_path / "jobs.parquet")
    (tmp_path / "models").mkdir()
    (tmp_path / "dbt_project.yml").write_text("name: check\nversion: '1.0'\nprofile: check\nmodel-paths: [models]\n")
    (tmp_path / "profiles.yml").write_text(f"check:\n  target: dev\n  outputs:\n    dev: {{type: duckdb, path: '{(tmp_path / 'w.duckdb').as_posix()}'}}\n")
    out = (tmp_path / "gold.parquet").as_posix()
    model = tmp_path / "models" / "job_counts.sql"
    model.write_text(f"{{{{ config(materialized='external', location='{out}') }}}}\nselect category, count(*) as jobs from read_parquet('{(tmp_path / 'jobs.parquet').as_posix()}') group by 1")
    (tmp_path / "models" / "schema.yml").write_text("models:\n  - name: job_counts\n    columns:\n      - name: category\n        data_tests: [unique, not_null]\n")

    result = run_dbt(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert duckdb.sql(f"SELECT * FROM read_parquet('{out}') ORDER BY 1").fetchall() == [("data_analyst", 1), ("data_engineer", 2)]

    model.write_text(model.read_text().replace("category, count(*)", "null as category, count(*)"))
    assert run_dbt(tmp_path).returncode != 0, "a failing data test must fail the build"


# --- Prefect: retries and failure states, without an account or a running server ------------

FLOW = """
from prefect import flow, task
attempts = []

@task(retries=2, retry_delay_seconds=0)
def fetch():
    attempts.append(1)
    if len(attempts) < 3:
        raise ConnectionError("temporary")
    return len(attempts)

@flow
def retried():
    return fetch()

@flow
def broken():
    raise ValueError("permanent")

print("attempts", retried())
print("state", broken(return_state=True).type.value)
"""


def test_prefect_retries_a_task_and_reports_a_failed_flow(tmp_path):
    (tmp_path / "flow.py").write_text(FLOW)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PREFECT_")}
    result = subprocess.run([sys.executable, str(tmp_path / "flow.py")], env={**env, **QUIET, "PREFECT_HOME": str(tmp_path / "home")},
                            cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=180)
    assert result.returncode == 0, result.stderr[-3000:]
    assert "attempts 3" in result.stdout and "state FAILED" in result.stdout
