"""Logs are structured and never contain private values (requirement N7)."""
from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest

from automation_engine.core.logs import MASK, configure_logging, log_context, redact

logger = logging.getLogger("automation_engine.test")


@pytest.fixture
def log(tmp_path):
    path = configure_logging(tmp_path, "INFO", 30, ["s3cret-value"])
    yield lambda: [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for handler in logging.getLogger().handlers[:]:
        if handler.formatter and handler.formatter.__class__.__module__ == "automation_engine.core.logs":
            logging.getLogger().removeHandler(handler)
            handler.close()


def test_records_are_json_with_context_and_utc_time(log):
    with log_context(run_id=7), log_context(batch_key="b"):
        logger.info("batch stored", extra={"records": 3})
    logger.info("outside")
    first, second = log()
    assert (first["message"], first["run_id"], first["batch_key"], first["records"]) == ("batch stored", 7, "b", 3)
    assert datetime.fromisoformat(first["time"]).utcoffset() == timedelta(0)
    assert "run_id" not in second


def test_private_fields_are_masked_at_any_depth_but_ids_stay():
    event = {"resume_path": "C:/cv.pdf", "resume_id": 4, "payload_bytes": 9, "job": [{"salary_target": 1, "title": "x"}], "Notes": "private"}
    assert redact(event) == {"resume_path": MASK, "resume_id": 4, "payload_bytes": 9, "job": [{"salary_target": MASK, "title": "x"}], "Notes": MASK}


def test_known_secrets_are_masked_in_messages_and_errors(log, capsys):
    try:
        raise RuntimeError("login with s3cret-value failed")
    except RuntimeError:
        logger.exception("tried %s", "s3cret-value")
    assert "s3cret-value" not in json.dumps(log()) + capsys.readouterr().err
    assert log()[0]["error_class"] == "RuntimeError" and log()[0]["trace"]


def test_error_cause_is_kept(log):
    try:
        try:
            raise KeyError("inner")
        except KeyError as error:
            raise RuntimeError("outer") from error
    except RuntimeError:
        logger.exception("failed")
    assert log()[0]["cause"] == "KeyError: 'inner'"


def test_library_noise_is_left_out_but_warnings_are_kept(log):
    logging.getLogger("httpx").info("request")
    logging.getLogger("httpx").warning("slow")
    assert [r["message"] for r in log()] == ["slow"]


def test_configuring_twice_does_not_duplicate_lines(log, tmp_path):
    configure_logging(tmp_path)
    logger.info("once")
    assert len(log()) == 1


def test_only_expired_engine_logs_are_deleted(tmp_path):
    old, recent, other = (tmp_path / n for n in ("engine-2020-01-01.jsonl", f"engine-{datetime.now(UTC).date() - timedelta(days=5)}.jsonl", "engine-notes-only.jsonl"))
    for path in (old, recent, other):
        path.write_text("{}")
    configure_logging(tmp_path, retention_days=30)
    assert not old.exists() and recent.exists() and other.exists()
