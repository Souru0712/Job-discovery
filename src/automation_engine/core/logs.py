"""Structured logging: JSON lines on disk, short text on the console, private values masked."""

from __future__ import annotations

import json
import logging
import sys
import traceback
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from automation_engine.core.errors import describe_error

MASK = "[redacted]"
# Requirement N7. Matched anywhere in a field name, so resume_path and salary_target are both covered.
PRIVATE_FIELD_PARTS = (
    "password", "secret", "token", "authorization", "cookie", "api_key", "conninfo", "dsn",
    "payload", "description", "notes", "salary", "resume", "evidence", "preference", "explanation",
)  # fmt: skip
_STANDARD_FIELDS = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}
_context: ContextVar[Mapping[str, object]] = ContextVar("log_context", default={})  # noqa: B039 - never mutated


@contextmanager
def log_context(**fields: object) -> Iterator[None]:
    """Add fields such as run_id or batch_key to every record logged inside the block."""
    token = _context.set({**_context.get(), **fields})
    try:
        yield
    finally:
        _context.reset(token)


def redact(value: object, name: str = "") -> object:
    """Mask private fields at any depth; ids and counts such as resume_id stay visible."""
    lowered = name.lower()
    if any(part in lowered for part in PRIVATE_FIELD_PARTS) and not lowered.endswith(
        ("_id", "_count", "_bytes", "_sha256")
    ):
        return MASK
    if isinstance(value, Mapping):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [redact(v) for v in value]
    return value


class _SafeFormatter(logging.Formatter):
    """Shared parts: UTC time, context, redaction and masking of known secrets."""

    def __init__(self, secrets: Sequence[str]) -> None:
        super().__init__()
        self._secrets = sorted(secrets, key=len, reverse=True)

    def _mask(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, MASK)
        return text

    def _fields(self, record: logging.LogRecord) -> dict[str, object]:
        extra = {k: v for k, v in vars(record).items() if k not in _STANDARD_FIELDS}
        return {k: redact(v, k) for k, v in {**_context.get(), **extra}.items()}


class JsonFormatter(_SafeFormatter):
    """One JSON object per line."""

    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            **self._fields(record),
        }
        if record.exc_info and record.exc_info[1]:
            error = record.exc_info[1]
            # The standard traceback text ends with str(error), which can contain row values.
            entry["error_class"] = type(error).__name__
            entry["error"] = describe_error(error)
            entry["trace"] = [f"{f.filename}:{f.lineno} {f.name}" for f in traceback.extract_tb(error.__traceback__)]
            if cause := error.__cause__ or (None if error.__suppress_context__ else error.__context__):
                entry["cause"] = f"{type(cause).__name__}: {describe_error(cause)}"
        return self._mask(json.dumps(entry, default=str, ensure_ascii=False))


class ConsoleFormatter(_SafeFormatter):
    """One readable line, without a stack trace; the JSON file has it."""

    def format(self, record: logging.LogRecord) -> str:
        text = f"{record.levelname:<7} {record.getMessage()}"
        if fields := " ".join(f"{k}={v}" for k, v in self._fields(record).items()):
            text += f"  [{fields}]"
        if record.exc_info and record.exc_info[1]:
            text += f"  {type(record.exc_info[1]).__name__}: {describe_error(record.exc_info[1])}"
        return self._mask(text)


def configure_logging(
    directory: Path, level: str = "INFO", retention_days: int = 30, secrets: Sequence[str] = ()
) -> Path:
    """Send application logs to a daily JSON file and to stderr, and return the file path."""
    directory.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).date()
    _delete_old_files(directory, today - timedelta(days=retention_days))

    # A file per day instead of a rotating handler: Windows cannot rename a log another process has open.
    path = directory / f"engine-{today.isoformat()}.jsonl"
    file_handler = logging.FileHandler(path, encoding="utf-8")
    file_handler.setFormatter(JsonFormatter(secrets))
    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(ConsoleFormatter(secrets))

    root = logging.getLogger()
    for old in root.handlers[:]:
        if isinstance(old.formatter, _SafeFormatter):
            root.removeHandler(old)
            old.close()
    root.addHandler(file_handler)
    root.addHandler(console)
    root.setLevel(logging.WARNING)  # libraries
    logging.getLogger("automation_engine").setLevel(level)
    return path


def _delete_old_files(directory: Path, oldest_kept: date) -> None:
    for path in directory.glob("engine-????-??-??.jsonl"):
        try:
            expired = date.fromisoformat(path.stem.removeprefix("engine-")) < oldest_kept
        except ValueError:
            continue
        if expired:
            path.unlink(missing_ok=True)
