"""Bronze files identify themselves, reveal any damage, and are never replaced."""
from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from uuid import uuid4

import pyarrow.parquet as pq
import pytest

from automation_engine.core.errors import EngineError
from automation_engine.ingestion.payload import CollectedRecord, Payload
from automation_engine.storage import bronze

RECORDS = [CollectedRecord({"title": "Ingénieur 数据", "n": None, "nested": [1, {"a": "b\0"}]}, "1", "https://example.com/1", "2026-01-01"), CollectedRecord({"title": ""})]


def payload(records=RECORDS) -> Payload:
    return Payload(records, "a" * 64, 123, is_complete=True, etag='"x"')


def metadata(records=RECORDS, source_key="csv:manual") -> bronze.BatchMetadata:
    return bronze.BatchMetadata(uuid4(), source_key, 2, datetime(2026, 1, 31, 23, 59, 59, 123456, UTC), "a" * 64, 123, '"x"', True, len(records))


def test_file_returns_exactly_what_was_written(tmp_path):
    meta = metadata()
    stored = bronze.write(tmp_path, meta, payload())
    assert stored.path == f"bronze/source_type=csv/dt=2026-01-31/manual__{meta.batch_key}__{stored.sha256[:16]}.parquet"
    assert stored.sha256 == hashlib.sha256((tmp_path / stored.path).read_bytes()).hexdigest()
    read, records = bronze.read(tmp_path, stored.path, stored.sha256)
    assert read == meta
    assert [(r.bronze_record_id, r.payload) for r in records] == [(f"{meta.batch_key}:{i}", r.payload) for i, r in enumerate(RECORDS)]
    assert bronze.describe(tmp_path, tmp_path / stored.path) == (meta, stored)


def test_file_follows_the_documented_contract(tmp_path):
    stored = bronze.write(tmp_path, metadata(), payload())
    table = pq.read_table(tmp_path / stored.path, partitioning=None)
    assert table.schema.equals(bronze.SCHEMA, check_metadata=False)
    assert table.column("external_id").to_pylist() == ["1", None]


def test_empty_batch_is_a_valid_file(tmp_path):
    stored = bronze.write(tmp_path, metadata([]), payload([]))
    assert bronze.read(tmp_path, stored.path, stored.sha256)[1] == []


def sample(size: int) -> list[int]:
    """Positions across the whole file, including both ends."""
    return sorted({0, 1, size - 2, size - 1, *range(0, size, size // 40)})


def test_truncation_is_detected(tmp_path):
    path = tmp_path / bronze.write(tmp_path, metadata(), payload()).path
    data = path.read_bytes()
    for length in sample(len(data)):
        path.write_bytes(data[:length])
        assert not bronze.is_intact(path), length
    path.write_bytes(data)
    assert bronze.is_intact(path)


def test_changed_byte_is_detected(tmp_path):
    path = tmp_path / bronze.write(tmp_path, metadata(), payload()).path
    data = bytearray(path.read_bytes())
    for position in sample(len(data)):
        data[position] ^= 1
        path.write_bytes(data)
        assert not bronze.is_intact(path), position
        data[position] ^= 1


def test_damaged_and_missing_files_are_refused(tmp_path):
    stored = bronze.write(tmp_path, metadata(), payload())
    path = tmp_path / stored.path
    path.write_bytes(path.read_bytes() + b"x")
    with pytest.raises(bronze.DamagedFileError, match="changed or damaged"):
        bronze.read(tmp_path, stored.path, stored.sha256)
    path.unlink()
    with pytest.raises(bronze.DamagedFileError, match="missing"):
        bronze.read(tmp_path, stored.path, stored.sha256)


def test_existing_file_is_never_replaced(tmp_path):
    meta = metadata()
    path = tmp_path / bronze.write(tmp_path, meta, payload()).path
    before = path.read_bytes()
    with pytest.raises(EngineError, match="never replaced"):
        bronze.write(tmp_path, meta, payload())
    assert path.read_bytes() == before


def test_scan_separates_batch_files_from_others(tmp_path):
    assert bronze.scan(tmp_path) == ([], [])
    meta = metadata(source_key="greenhouse:a__b")
    path = tmp_path / bronze.write(tmp_path, meta, payload()).path
    partial = path.with_name(path.name + ".tmp")
    partial.write_bytes(b"")
    (path.parent / "other.parquet").touch()
    (path.parent / "desktop.ini").touch()
    found, foreign = bronze.scan(tmp_path)
    assert {(f.path, f.batch_key, f.is_partial) for f in found} == {(path, meta.batch_key, False), (partial, meta.batch_key, True)}
    assert foreign == [path.parent / "other.parquet"]
