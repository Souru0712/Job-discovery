"""engine source: register sources and record what a person concluded about collecting them (ADR-012)."""

from __future__ import annotations

import re
import sys
from datetime import UTC, datetime
from typing import Annotated, Literal

import typer

from automation_engine.cli.common import command
from automation_engine.core.errors import EngineError
from automation_engine.ingestion.source_types import SOURCE_TYPES
from automation_engine.storage import sources
from automation_engine.storage.database import connect

app = typer.Typer(no_args_is_help=True, help="Sources and permission to collect them")

Key = Annotated[str, typer.Argument(help="type:board, for example csv:manual", show_default=False)]
Finding = Literal["permitted", "not_addressed", "prohibited"]
_MAX_KEY_LENGTH = 60  # part of every Bronze file name, and Windows limits the length of a path


@app.command("add")
def add(source_key: Key) -> None:
    """Register a source. It stays disabled, and registering it gives no permission."""
    with command("source add") as settings:
        if not re.fullmatch(r"[a-z0-9_]+:[A-Za-z0-9_.-]+", source_key) or len(source_key) > _MAX_KEY_LENGTH:
            raise EngineError(f"{source_key!r} must look like csv:manual and have at most {_MAX_KEY_LENGTH} characters")
        source_type = source_key.split(":", 1)[0]
        if source_type not in SOURCE_TYPES:
            raise EngineError(f"Unknown type {source_type!r}. Known: {', '.join(SOURCE_TYPES)}")
        with connect(settings, autocommit=True) as conn:
            is_new = sources.add(conn, source_key, source_type, SOURCE_TYPES[source_type].lists_all_open)
        typer.echo(f"{source_key}: {'registered, disabled' if is_new else 'already registered, unchanged'}")
        typer.echo(f"Next: read its terms, then run  engine source assess {source_key}")


@app.command("list")
def list_all() -> None:
    """Show every source and whether it may be collected."""
    with command("source list") as settings, connect(settings, autocommit=True) as conn:
        found = sources.find_all(conn)
        if not found:
            typer.echo("No source is registered")
        for source in found:
            review = f", review due {source.review_due_on}" if source.review_due_on else ""
            connector = "" if SOURCE_TYPES[source.source_type].has_connector else ", no connector yet"
            typer.echo(f"{source.source_key}: {source.obstacle or 'may be collected'}{review}{connector}")


@app.command("assess")
def assess(
    source_key: Key,
    assessed_by: Annotated[str, typer.Option("--by", prompt="Your name", help="Person who read the terms")],
    assessed_on: Annotated[datetime, typer.Option("--read-on", prompt="Date you read the terms", formats=["%Y-%m-%d"])],
    terms_url: Annotated[
        str, typer.Option("--terms", prompt="Link to the terms you read, or for a CSV file where the data comes from")
    ],
    automated_access: Annotated[
        Finding, typer.Option("--automated-access", prompt="What do they say about automated collection?")
    ],
    data_retention: Annotated[
        Finding, typer.Option("--data-retention", prompt="What do they say about keeping the data permanently?")
    ],
    decision: Annotated[Literal["approved", "rejected"], typer.Option("--decision", prompt="Your decision")],
    rationale: Annotated[str, typer.Option("--rationale", prompt="Your reasoning")],
    review_due_on: Annotated[
        datetime, typer.Option("--review-due", prompt="Read them again before", formats=["%Y-%m-%d"])
    ],
    terms_version: Annotated[str | None, typer.Option(help="Version or date printed on the terms")] = None,
    conditions: Annotated[str | None, typer.Option(help="Limits to respect, such as a request rate")] = None,
) -> None:
    """Record your conclusion after reading the terms of one source. It is added to the history and cannot be edited."""
    with command("source assess") as settings, connect(settings, autocommit=True) as conn:
        source = sources.find(conn, source_key)
        assessment = {
            "assessed_by": assessed_by.strip(),
            "assessed_on": assessed_on.date(),
            "terms_url": terms_url.strip(),
            "terms_version": terms_version,
            "automated_access": automated_access,
            "data_retention": data_retention,
            "conditions": conditions,
            "decision": decision,
            "rationale": rationale.strip(),
            "review_due_on": review_due_on.date(),
        }
        if problems := _problems(source.source_type, assessment):
            raise EngineError("Not recorded: " + "; ".join(problems))
        typer.echo()
        for name, value in assessment.items():
            typer.echo(f"  {name:<17} {value if value is not None else '(none)'}")
        # Requirement F2: a person decides. A script or a scheduled run has no terminal to answer from.
        if not sys.stdin.isatty():
            raise EngineError("Not recorded: an assessment is a person's decision, so run this in a terminal")
        if typer.prompt(f"\nThis is my own conclusion. Type {source_key} to record it") != source_key:
            raise EngineError("Not recorded: the source key did not match")
        sources.record_assessment(conn, source.job_source_id, assessment)
        typer.echo(f"Recorded. {source_key}: {sources.find(conn, source_key).obstacle or 'may be collected'}")


def _problems(source_type: str, assessment: dict[str, object]) -> list[str]:
    """Explain up front what the database would refuse, plus what only makes sense to ask of a person."""
    today = datetime.now(UTC).date()
    found = [f"{name} is empty" for name in ("assessed_by", "terms_url", "rationale") if not assessment[name]]
    if source_type != "csv" and not re.match(r"https?://\S+$", str(assessment["terms_url"])):
        found.append("terms_url must be a link to the terms of the source")
    if str(assessment["assessed_on"]) > str(today):
        found.append("the date you read the terms is in the future")
    if str(assessment["review_due_on"]) <= str(today):
        found.append("the review date must be in the future")
    if assessment["decision"] == "approved" and "prohibited" in (
        assessment["automated_access"],
        assessment["data_retention"],
    ):
        found.append("a source whose terms prohibit collection or retention cannot be approved")
    return found


@app.command("history")
def history(source_key: Key) -> None:
    """Show every assessment of a source, newest first."""
    with command("source history") as settings, connect(settings, autocommit=True) as conn:
        found = sources.assessments(conn, sources.find(conn, source_key).job_source_id)
        if not found:
            typer.echo(f"{source_key} was never assessed")
        for assessment in found:
            for name, value in assessment.items():
                typer.echo(f"{name:<17} {value if value is not None else '(none)'}")
            typer.echo()


@app.command("enable")
def enable(source_key: Key) -> None:
    """Allow collection of an approved source."""
    with command("source enable") as settings, connect(settings, autocommit=True) as conn:
        source = sources.find(conn, source_key)
        if not source.has_approval:
            raise EngineError(
                f"{source_key} cannot be enabled: {source.obstacle}. Run `engine source assess {source_key}`"
            )
        if not SOURCE_TYPES[source.source_type].has_connector:
            raise EngineError(f"{source_key} cannot be enabled: there is no connector for {source.source_type} yet")
        sources.set_enabled(conn, source.job_source_id, True)
        typer.echo(f"{source_key}: enabled")


@app.command("disable")
def disable(source_key: Key) -> None:
    """Stop collection of a source at once. Its data stays."""
    with command("source disable") as settings, connect(settings, autocommit=True) as conn:
        sources.set_enabled(conn, sources.find(conn, source_key).job_source_id, False)
        typer.echo(f"{source_key}: disabled")
