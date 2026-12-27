"""What every collector returns, whatever the source."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class CollectedRecord:
    """One record as the source sent it, with the few values that Bronze keeps as columns."""

    payload: Mapping[str, object]
    external_id: str | None = None
    source_url: str | None = None
    posted_at_raw: str | None = None


@dataclass(frozen=True)
class Payload:
    """A complete response, split into records but not interpreted."""

    records: Sequence[CollectedRecord]
    sha256: str  # of the response as received, for change detection
    size_bytes: int
    is_complete: bool
    etag: str | None = None
