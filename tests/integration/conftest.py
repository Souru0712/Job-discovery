"""Shared fixtures. Every test database is created on the configured server and dropped afterwards."""
from __future__ import annotations

from collections.abc import Iterator

import pytest

from automation_engine.core.settings import Settings, get_settings
from tools.schema_db import temporary_database


@pytest.fixture(scope="session")
def settings() -> Settings:
    return get_settings()


@pytest.fixture(scope="session")
def database_name() -> Iterator[str]:
    """A migrated database. Tests must roll back what they write."""
    with temporary_database() as name:
        yield name
