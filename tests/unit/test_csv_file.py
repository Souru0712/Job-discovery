"""A CSV file is split into records without losing anything, or refused as a whole."""
from __future__ import annotations

import csv
import hashlib
import io

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from automation_engine.core.errors import EngineError
from automation_engine.core.settings import PROJECT_ROOT
from automation_engine.ingestion.csv_file import collect_csv
from automation_engine.processing.listings import CSV_COLUMNS, RawRecord, normalize_batch, normalize_csv

HEADER = "title,company,url\n"


@pytest.fixture
def collect(tmp_path):
    def run(data: str | bytes):
        path = tmp_path / "jobs.csv"
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        return collect_csv(path)
    return run


def test_records_and_hash(collect):
    data = "\ufeffTitle, Company ,URL\r\nEngineer,Sample Co,https://example.com/1\r\n,,\r\n\r\n\"a \"\"quoted\"\"\nline\",b,c\r\n".encode()
    payload = collect(data)
    assert [r.payload for r in payload.records] == [{"title": "Engineer", "company": "Sample Co", "url": "https://example.com/1"}, {"title": 'a "quoted"\nline', "company": "b", "url": "c"}]
    assert (payload.sha256, payload.size_bytes, payload.is_complete) == (hashlib.sha256(data).hexdigest(), len(data), True)
    assert payload.records[0].source_url == "https://example.com/1"


def test_row_with_other_field_count_keeps_all_its_cells(collect):
    records = collect(HEADER + "a,b\na,b,c,d\n").records
    assert [r.payload["_cells"] for r in records] == [["a", "b"], ["a", "b", "c", "d"]]


@pytest.mark.parametrize("data,message", [
    (HEADER + 'a,"never closed,c\nd,e,f\n', "malformed near line"), (HEADER + 'a,"b"x,c\n', "malformed near line"),
    ((HEADER + "é").encode("cp1252"), "not UTF-8"), ("title;company;url\n", "Unknown columns"), ("title,company,url,salary\n", "Unknown columns: 'salary'"),
    ("title,company\n", "Missing columns: url or external_id"), ("title,title,company,url\n", "appears twice"), ("", "Missing columns"),
])
def test_unreliable_file_is_refused_as_a_whole(collect, data, message):
    with pytest.raises(EngineError, match=message):
        collect(data)


def test_header_without_rows_is_an_empty_batch(collect):
    assert collect(HEADER).records == []


@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None)
@given(st.lists(st.tuples(*[st.text(st.characters(exclude_categories=("Cs",)), max_size=10)] * 3), max_size=8))
def test_whatever_a_csv_writer_produces_comes_back_unchanged(tmp_path_factory, rows):
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(["title", "company", "url"])
    writer.writerows(rows)
    path = tmp_path_factory.mktemp("csv") / "x.csv"
    path.write_bytes(text.getvalue().encode())
    expected = [list(r) for r in rows if any(cell.strip() for cell in r)]
    assert [list(r.payload.values()) for r in collect_csv(path).records] == expected


def test_documented_sample_is_valid():
    payload = collect_csv(PROJECT_ROOT / "docs/examples/jobs.sample.csv")
    accepted, rejects = normalize_batch([RawRecord(str(i), r.payload) for i, r in enumerate(payload.records)], normalize_csv)
    assert (len(accepted), rejects) == (3, [])
    assert list(payload.records[0].payload) == list(CSV_COLUMNS)
