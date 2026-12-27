"""The kinds of source the engine knows. Listing one here gives no permission to collect it (ADR-012)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SourceType:
    """What is true for every source of a type."""

    lists_all_open: bool  # one fetch returns every open job, so absence can mean closed
    has_connector: bool


SOURCE_TYPES = {
    "csv": SourceType(lists_all_open=False, has_connector=True),
    # Registered so that their terms can be assessed. No code contacts them.
    "greenhouse": SourceType(lists_all_open=True, has_connector=False),
    "lever": SourceType(lists_all_open=True, has_connector=False),
    "ashby": SourceType(lists_all_open=True, has_connector=False),
}
