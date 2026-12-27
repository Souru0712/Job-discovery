"""Copies of one database, made and restored by PostgreSQL's own programs inside a server container.

Both directions are streams, so no unencrypted copy is ever a file on this computer. Each `docker exec` runs exactly one
process: a leftover helper process would be taken for a crashed one by PostgreSQL (E-017).
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, suppress
from datetime import datetime
from threading import Thread
from typing import BinaryIO

import psycopg

from automation_engine.core.errors import EngineError
from automation_engine.core.settings import Settings
from automation_engine.storage.database import Role

# A quoted word after one of these is a name. Anything else in quotes can be somebody's data.
_QUOTED = re.compile(r'(?P<name>\b(?:table|relation|role|database|schema|constraint|function|column) )?"')


@contextmanager
def program(arguments: Sequence[str], name: str, writes_to_us: bool = True) -> Iterator[BinaryIO]:
    """Run a program and give access to its output, or to its input. Leaving the block fails if the program failed."""
    try:
        process = subprocess.Popen(  # noqa: S603 - a list of arguments, without a shell
            arguments,
            stdin=subprocess.DEVNULL if writes_to_us else subprocess.PIPE,
            stdout=subprocess.PIPE if writes_to_us else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except OSError as error:
        raise EngineError(f"{name} could not be started: {error.strerror}") from None
    messages: list[bytes] = []
    pipe = process.stdout if writes_to_us else process.stdin
    assert pipe is not None and process.stderr is not None  # noqa: S101 - narrows the types
    # Read at the same time, because a program with a full error pipe stops working.
    reader = Thread(target=lambda stream: messages.append(stream.read()), args=(process.stderr,), daemon=True)
    reader.start()
    try:
        try:
            yield pipe  # type: ignore[misc]
            pipe.close()
        except OSError:
            # Often the program ended early, and its own message says more than "broken pipe".
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=2)
            if not process.returncode:
                raise
        code = process.wait()
        reader.join()
        if code:
            raise EngineError(f"{name} failed with exit code {code}: {_safe_text(messages)}")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        with suppress(OSError):  # closing flushes what a dead program can no longer take
            pipe.close()


def _safe_text(messages: Sequence[bytes]) -> str:
    """Keep the error lines of a message, each only up to the first value that PostgreSQL quotes in it."""
    lines = b"".join(messages).decode("utf-8", "replace").splitlines()
    wanted = [_up_to_value(line.strip()) for line in lines if re.search(r"error|fatal", line, re.IGNORECASE)]
    return " / ".join(wanted[:3])[:500] or "no message"


def _up_to_value(line: str) -> str:
    position = 0
    while match := _QUOTED.search(line, position):
        if not match["name"]:
            return line[: match.start()] + "..."
        position = line.find('"', match.end()) + 1 or len(line)
    return line


@contextmanager
def dump(settings: Settings, snapshot: str) -> Iterator[BinaryIO]:
    """Stream a dump of the state that an exported snapshot sees.

    A server other than the one that exported the snapshot refuses it, so the dump cannot come from the wrong container.
    """
    # The container trusts its own user, so no password is passed.
    command = ["pg_dump", "--no-password", "--username", Role.OWNER, "--dbname", settings.db_name,
               "--format=custom", "--compress=zstd", f"--snapshot={snapshot}"]  # fmt: skip
    with program(["docker", "exec", settings.db_container, *command], "pg_dump") as stream:
        yield stream


@contextmanager
def restore(settings: Settings) -> Iterator[BinaryIO]:
    """Take a dump as a stream and restore it completely, or not at all."""
    command = ["pg_restore", "--no-password", "--username", Role.OWNER, "--dbname", settings.db_name,
               "--exit-on-error", "--single-transaction"]  # fmt: skip
    with program(["docker", "exec", "--interactive", settings.db_container, *command], "pg_restore", False) as stream:
        yield stream


def freeze(conn: psycopg.Connection) -> tuple[str, datetime, str]:
    """Fix the state that this transaction and a dump will see. Return snapshot, database time and server version."""
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    # The connection waits while the dump runs, however long that takes.
    conn.execute("SET LOCAL idle_in_transaction_session_timeout = 0")
    row = conn.execute(
        "SELECT pg_export_snapshot(), statement_timestamp(), current_setting('server_version')"
    ).fetchone()
    assert row is not None  # noqa: S101 - narrows the type; the query always returns a row
    return row
