"""Collect jobs from a CSV file that the user wrote. The format is described in docs/csv_import.md."""

from __future__ import annotations

import csv
import hashlib
import io
from pathlib import Path

from automation_engine.core.errors import EngineError
from automation_engine.ingestion.payload import CollectedRecord, Payload
from automation_engine.processing.listings import CSV_COLUMNS


def collect_csv(path: Path) -> Payload:
    """Read the file and split it into records. A file that cannot be split reliably is refused as a whole."""
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise EngineError("The file is not UTF-8. In Excel, save it as 'CSV UTF-8 (Comma delimited)'") from None

    # strict: a missing closing quote would otherwise swallow the rows that follow it without an error.
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    try:
        header = [name.strip().lower() for name in next(reader, [])]
        _check_header(header)
        records = [_record(header, cells) for cells in reader if any(cell.strip() for cell in cells)]
    except csv.Error as error:
        raise EngineError(f"The CSV is malformed near line {reader.line_num}: {error}. Nothing was imported") from None
    return Payload(records, hashlib.sha256(data).hexdigest(), len(data), is_complete=True)


def _check_header(header: list[str]) -> None:
    unknown = sorted(set(header) - set(CSV_COLUMNS))
    if unknown:
        raise EngineError(f"Unknown columns: {', '.join(map(repr, unknown))}. Allowed: {', '.join(CSV_COLUMNS)}")
    if len(set(header)) != len(header):
        raise EngineError("A column appears twice in the header")
    missing = [name for name in ("title", "company") if name not in header]
    if not {"url", "external_id"} & set(header):
        missing.append("url or external_id")
    if missing:
        raise EngineError(f"Missing columns: {', '.join(missing)}")


def _record(header: list[str], cells: list[str]) -> CollectedRecord:
    payload: dict[str, object] = dict(zip(header, cells, strict=False))
    if len(cells) != len(header):
        payload["_cells"] = cells  # keeps what does not fit the header; the row is rejected when it is loaded
    return CollectedRecord(
        payload,
        external_id=str(payload.get("external_id") or "").strip() or None,
        source_url=str(payload.get("url") or "").strip() or None,
        posted_at_raw=str(payload.get("posted_at") or "").strip() or None,
    )
