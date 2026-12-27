"""Rules that turn a CSV row into an advert, and the promise that a refusal never quotes the data."""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from automation_engine.processing.listings import (
    CSV_COLUMNS,
    SALARY_INTERVALS,
    RawRecord,
    RecordError,
    normalize_batch,
    normalize_company,
    normalize_csv,
    normalize_title,
)

VALID = {"title": "Data Engineer", "company": "Sample Co", "url": "https://example.com/1"}


def row(**cells: str) -> dict[str, str]:
    return {name: "" for name in CSV_COLUMNS} | VALID | cells


def test_every_field_is_parsed():
    listing = normalize_csv(row(
        title=" Sr.  Data\u00a0Engineer ", company="Sample Co., Inc.", url="https://Example.com/a/?utm_source=x&id=7#top", requisition_id="R-1",
        locations="Austin, Texas, us; Remote; ; remote", employment_type="Full-Time", workplace_type="On-site", salary_min="85000", salary_max="100000.5",
        salary_currency="usd", salary_interval="Year", posted_at="2026-01-31", description="  Line one \r\nline two\n"))
    assert (listing.title, listing.normalized_title) == ("Sr. Data Engineer", "senior data engineer")
    assert (listing.company_name, listing.normalized_company) == ("Sample Co., Inc.", "sample")
    assert [(p.raw_text, p.location_key, p.country_code) for p in listing.locations] == [("Austin, Texas, us", "us|texas|austin", "US"), ("Remote", "||remote", None)]
    assert (listing.employment_type, listing.workplace_type) == ("full_time", "onsite")
    assert (listing.salary_min, listing.salary_max, listing.salary_currency, listing.salary_interval) == (Decimal("85000.00"), Decimal("100000.50"), "USD", "year")
    assert (listing.posted_at, listing.posted_at_basis) == (datetime(2026, 1, 31, tzinfo=UTC), "first_published")
    assert listing.description_text == "Line one\nline two"
    assert listing.source_url.endswith("#top")


def test_empty_means_not_stated():
    listing = normalize_csv(row())
    assert (listing.salary_min, listing.salary_currency, listing.posted_at, listing.posted_at_basis, listing.employment_type, listing.locations) == (None, None, None, None, None, ())


@pytest.mark.parametrize("first,second,same", [
    ("https://example.com/job", "http://EXAMPLE.com:443/job/", True), ("https://example.com/job?id=1&utm_campaign=x", "https://example.com/job?id=1&gclid=2", True),
    ("https://example.com/job?id=1", "https://example.com/job?id=2", False), ("https://example.com/Job", "https://example.com/job", False),
])
def test_links_to_the_same_page_identify_the_same_advert(first, second, same):
    assert (normalize_csv(row(url=first)).external_id == normalize_csv(row(url=second)).external_id) is same


@pytest.mark.parametrize("cells,message", [
    ({"title": " "}, "title: required"), ({"company": ""}, "company: required"), ({"url": ""}, "url: required when external_id is empty"),
    ({"url": "javascript:alert(1)"}, "url: not a valid http"), ({"url": "https://user:hunter2@example.com/"}, "url: must not contain a login"),
    ({"url": "https://example.com:99999/"}, "url: not a valid link"), ({"url": "https://["}, "url: not a valid link"),
    ({"salary_min": "1,200"}, "salary_min: must be a plain number"), ({"salary_min": "1.200"}, "salary_min: must be a plain number"),
    ({"salary_min": "\u0661\u0662"}, "salary_min: must be a plain number"), ({"salary_min": "-5"}, "salary_min: must be a plain number"),
    ({"salary_min": "5"}, "required with a salary"), ({"salary_min": "9", "salary_max": "5", "salary_currency": "USD", "salary_interval": "year"}, "salary_min: above salary_max"),
    ({"salary_max": "9999999999", "salary_currency": "USD", "salary_interval": "hour"}, "implausibly high"), ({"salary_currency": "dollar"}, "salary_currency: must be"),
    # Python's lenient parsers would read the first two as real dates, one of them in 1970.
    ({"posted_at": "1700000000"}, "posted_at: must be a date"), ({"posted_at": "20260131"}, "posted_at: must be a date"), ({"posted_at": "31/01/2026"}, "posted_at: must be a date"),
    ({"posted_at": "2026-02-30"}, "posted_at: no such date"), ({"employment_type": "gig"}, "employment_type: must be one of"),
    ({"title": "x" * 501}, "title: longer than 500"), ({"description": "a\0b"}, "description: contains a NUL character"),
    ({"title": "\ufdfa" * 400}, "title: too long after normalization"), ({"locations": ";".join(map(str, range(51)))}, "more than 50 entries"),
    ({"_cells": ["a"]}, "number of fields differs"),
])
def test_refusals_name_field_and_rule(cells, message):
    with pytest.raises(RecordError) as error:
        normalize_csv(row(**cells))
    assert message in str(error.value)


def test_all_problems_are_reported_at_once():
    with pytest.raises(RecordError) as error:
        normalize_csv(row(title="", salary_min="x", posted_at="x", workplace_type="moon"))
    assert [part.split(":")[0] for part in str(error.value).split("; ")] == ["title", "salary_min", "posted_at", "workplace_type"]


def test_highest_storable_salary_is_accepted_for_every_interval():
    for interval, factor in SALARY_INTERVALS.items():
        highest = min(10**10, -(-(10**12) // factor)) - 1
        assert normalize_csv(row(salary_max=str(highest), salary_currency="VND", salary_interval=interval)).salary_max == highest


def test_content_hash_follows_what_the_advert_says_and_nothing_else():
    base = normalize_csv(row(external_id="1", salary_min="5", salary_currency="USD", salary_interval="hour")).content_hash()
    assert normalize_csv(row(external_id="1", url="https://example.com/moved", requisition_id="9", salary_min="5.00", salary_currency="usd", salary_interval="HOUR")).content_hash() == base
    for change in ({"title": "x"}, {"company": "x"}, {"locations": "x"}, {"salary_min": "6"}, {"description": "x"}, {"posted_at": "2026-01-01"}, {"workplace_type": "remote"}):
        assert normalize_csv(row(**({"external_id": "1", "salary_min": "5", "salary_currency": "USD", "salary_interval": "hour"} | change))).content_hash() != base, change


@pytest.mark.parametrize("name,key", [("ACME, Inc.", "acme"), ("Acme Co. Ltd", "acme"), ("S.A.", "sa"), ("Limited", "limited"), ("Macy's", "macys"),
                                      ("R&D Partners LLC", "r and d partners"), ("数据公司", "数据公司"), ("!!!", "!!!")])
def test_company_key(name, key):
    assert normalize_company(name) == key


@pytest.mark.parametrize("title,key", [("Sr. Data Eng.", "senior data engineer"), ("C++ / C# Developer", "c++ c# developer"), ("???", "???")])
def test_title_key(title, key):
    assert normalize_title(title) == key


def test_batch_keeps_the_first_of_two_records_with_one_identity():
    records = [RawRecord(f"b:{i}", row(external_id=x)) for i, x in enumerate(["a", "b", "a"])]
    accepted, rejects = normalize_batch(records, normalize_csv)
    assert [a.bronze_record_id for a in accepted] == ["b:0", "b:1"]
    assert [(r.bronze_record_id, r.error_message) for r in rejects] == [("b:2", "same advert as record 1 of this batch")]


# The checks run next to other tests, so slow generation says nothing about the code.
@settings(suppress_health_check=[HealthCheck.too_slow], deadline=None)
@given(st.lists(st.fixed_dictionaries({}, optional={name: st.text(max_size=40) for name in CSV_COLUMNS}), max_size=5))
def test_any_text_is_accepted_or_rejected_but_never_lost_or_quoted(rows):
    marked = [{k: v + "§SECRET§" for k, v in cells.items()} for cells in rows]
    accepted, rejects = normalize_batch([RawRecord(str(i), cells) for i, cells in enumerate(marked)], normalize_csv)
    assert sorted([a.bronze_record_id for a in accepted] + [r.bronze_record_id for r in rejects]) == sorted(map(str, range(len(rows))))
    assert not any("SECRET" in r.error_message for r in rejects)
