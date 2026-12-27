"""Bronze files: raw batches as Parquet, written once and never changed.

A file name holds the batch key and the start of the file's own hash. Any file can therefore be matched to its batch and
checked for damage without the database, which recovery depends on (ADR-011).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import UUID

import pyarrow as pa
import pyarrow.parquet as pq

from automation_engine.core.errors import EngineError
from automation_engine.ingestion.payload import Payload
from automation_engine.processing.listings import RawRecord

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
SCHEMA = pa.schema(
    [
        pa.field("bronze_record_id", pa.string(), nullable=False),
        pa.field("batch_key", pa.string(), nullable=False),
        pa.field("source_key", pa.string(), nullable=False),
        pa.field("external_id", pa.string()),
        pa.field("source_url", pa.string()),
        pa.field("collected_at", pa.timestamp("us", tz="UTC"), nullable=False),
        pa.field("posted_at_raw", pa.string()),
        pa.field("payload_json", pa.string(), nullable=False),
        pa.field("schema_version", pa.int32(), nullable=False),
    ]
)
_HASH_LENGTH = 16
_NAME = re.compile(
    rf"(?P<board>.+)__(?P<batch_key>[0-9a-f-]{{36}})__(?P<hash>[0-9a-f]{{{_HASH_LENGTH}}})\.parquet(?P<partial>\.tmp)?"
)


class DamagedFileError(EngineError):
    """A Bronze file is missing, or its content is not what was written."""


@dataclass(frozen=True)
class BatchMetadata:
    """What a file says about its batch; enough to recreate the database row."""

    batch_key: UUID
    source_key: str
    attempt: int
    collected_at: datetime
    payload_sha256: str
    payload_bytes: int
    etag: str | None
    is_complete: bool
    records: int


@dataclass(frozen=True)
class StoredFile:
    """A durable file, as the database refers to it."""

    path: str  # relative to the data root, with forward slashes
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class FoundFile:
    """A file seen by a scan. Its name is trusted, its content is not checked yet."""

    path: Path
    batch_key: UUID
    is_partial: bool


def write(root: Path, metadata: BatchMetadata, payload: Payload) -> StoredFile:
    """Write a batch so that the final name only ever refers to a complete, flushed file."""
    data = _encode(metadata, payload)
    sha256 = hashlib.sha256(data).hexdigest()
    source_type, board = metadata.source_key.split(":", 1)
    folder = root / "bronze" / f"source_type={source_type}" / f"dt={metadata.collected_at.date().isoformat()}"
    folder.mkdir(parents=True, exist_ok=True)
    partial = folder / f"{board}__{metadata.batch_key}__{sha256[:_HASH_LENGTH]}.parquet.tmp"
    try:
        with partial.open("xb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        final = finish(partial)
    except OSError:
        discard(partial)
        raise
    return StoredFile(final.relative_to(root).as_posix(), sha256, len(data))


def _encode(metadata: BatchMetadata, payload: Payload) -> bytes:
    key, records = str(metadata.batch_key), payload.records
    count = len(records)
    columns = [
        [f"{key}:{position}" for position in range(count)],
        [key] * count,
        [metadata.source_key] * count,
        [r.external_id for r in records],
        [r.source_url for r in records],
        [metadata.collected_at] * count,
        [r.posted_at_raw for r in records],
        [json.dumps(r.payload, ensure_ascii=False, separators=(",", ":")) for r in records],
        [SCHEMA_VERSION] * count,
    ]
    described = {
        "batch_key": key,
        "source_key": metadata.source_key,
        "attempt": metadata.attempt,
        "collected_at": metadata.collected_at.isoformat(),
        "payload_sha256": metadata.payload_sha256,
        "payload_bytes": metadata.payload_bytes,
        "etag": metadata.etag,
        "is_complete": metadata.is_complete,
        "records": metadata.records,
        "schema_version": SCHEMA_VERSION,
    }
    schema = SCHEMA.with_metadata({"automation_engine": json.dumps(described)})
    arrays = [pa.array(values, type=field.type) for values, field in zip(columns, schema, strict=True)]
    sink = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_arrays(arrays, schema=schema), sink, compression="zstd")
    return sink.getvalue().to_pybytes()  # type: ignore[no-any-return, unused-ignore]


def finish(partial: Path) -> Path:
    """Give a complete partial file its final name, without ever replacing a file."""
    final = partial.with_name(partial.name.removesuffix(".tmp"))
    if final.exists():
        raise EngineError(f"{final.name} exists already; Bronze files are never replaced")
    partial.rename(final)
    return final


def discard(partial: Path) -> None:
    """Remove a partial file. If Windows still holds it, the next recovery removes it."""
    try:
        partial.unlink(missing_ok=True)
    except OSError as error:
        logger.warning("partial file could not be removed yet", extra={"file": partial.name, "reason": error.strerror})


def scan(root: Path) -> tuple[list[FoundFile], list[Path]]:
    """List every batch file, and every other Parquet or temporary file, which does not belong here."""
    found, foreign = [], []
    for folder, _, names in os.walk(root / "bronze"):
        for name in names:
            path = Path(folder, name)
            if match := _NAME.fullmatch(name):
                found.append(FoundFile(path, UUID(match["batch_key"]), match["partial"] is not None))
            elif name.endswith((".parquet", ".tmp")):
                foreign.append(path)
    return found, foreign


def is_intact(path: Path) -> bool:
    """Tell whether the content still matches the hash in the file's name."""
    match = _NAME.fullmatch(path.name)
    return match is not None and file_hash(path).startswith(match["hash"])


def file_hash(path: Path) -> str:
    """Return the SHA-256 of a file."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def describe(root: Path, path: Path) -> tuple[BatchMetadata, StoredFile]:
    """Read what an intact file says about its batch."""
    with pq.ParquetFile(path) as file:
        metadata = _metadata(path, file.schema_arrow, file.metadata.num_rows)
    return metadata, StoredFile(path.relative_to(root).as_posix(), file_hash(path), path.stat().st_size)


def read(root: Path, relative_path: str, sha256: str) -> tuple[BatchMetadata, list[RawRecord]]:
    """Read a batch after checking that the file is exactly the one that was stored."""
    path = root / relative_path
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise DamagedFileError(f"Bronze file {path.name} is missing. Restore it from a backup") from None
    if hashlib.sha256(data).hexdigest() != sha256:
        raise DamagedFileError(f"Bronze file {path.name} was changed or damaged. Restore it from a backup")
    with pq.ParquetFile(pa.BufferReader(data)) as file:
        table = file.read()
    metadata = _metadata(path, table.schema, table.num_rows)
    ids, payloads = table.column("bronze_record_id").to_pylist(), table.column("payload_json").to_pylist()
    return metadata, [RawRecord(i, json.loads(p)) for i, p in zip(ids, payloads, strict=True)]


def _metadata(path: Path, schema: pa.Schema, rows: int) -> BatchMetadata:
    raw = json.loads((schema.metadata or {}).get(b"automation_engine", b"{}"))
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise DamagedFileError(f"Bronze file {path.name} has schema version {raw.get('schema_version')}")
    if raw["records"] != rows or raw["batch_key"] not in path.name:
        raise DamagedFileError(f"Bronze file {path.name} contradicts its own metadata")
    return BatchMetadata(
        batch_key=UUID(raw["batch_key"]),
        source_key=raw["source_key"],
        attempt=raw["attempt"],
        collected_at=datetime.fromisoformat(raw["collected_at"]),
        payload_sha256=raw["payload_sha256"],
        payload_bytes=raw["payload_bytes"],
        etag=raw["etag"],
        is_complete=raw["is_complete"],
        records=raw["records"],
    )
