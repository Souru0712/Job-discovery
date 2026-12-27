"""Turn raw records into validated adverts. Pure functions: no files, no database, no clock."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit

# Raise this when a rule below changes the result for the same input, so that snapshots show which rules made them.
NORMALIZER_VERSION = 1

EMPLOYMENT_TYPES = ("full_time", "part_time", "contract", "temporary", "internship")
WORKPLACE_TYPES = ("remote", "hybrid", "onsite")
# Factors of the generated column job_listings.salary_max_annual.
SALARY_INTERVALS = {"year": 1, "month": 12, "week": 52, "day": 260, "hour": 2080}

_MAX_LENGTH = {"external_id": 300, "url": 2000, "requisition_id": 200, "title": 500, "company": 300}
_MAX_LOCATION_LENGTH = 200
_MAX_LOCATIONS = 50
_MAX_INDEXED_BYTES = 2000  # PostgreSQL refuses index entries above about 2700 bytes
_MAX_ANNUAL_SALARY = Decimal(10) ** 12  # limit of job_listings.salary_max_annual
_LEGAL_SUFFIXES = frozenset(
    ("inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "gmbh", "ag", "sa", "plc",
     "bv", "ab", "oy", "srl", "sas", "pty", "lp", "llp")
)  # fmt: skip
_TITLE_ABBREVIATIONS = {"sr": "senior", "jr": "junior", "eng": "engineer", "engr": "engineer", "mgr": "manager"}
_TRACKING_PARAMETERS = frozenset({"gclid", "fbclid", "msclkid"})


@dataclass(frozen=True)
class RawRecord:
    """One record as stored in Bronze."""

    bronze_record_id: str
    payload: Mapping[str, object]


@dataclass(frozen=True)
class Location:
    """A location as advertised, with its parts when the advert states them unambiguously."""

    location_key: str
    raw_text: str
    city: str | None = None
    region: str | None = None
    country_code: str | None = None


@dataclass(frozen=True)
class Listing:
    """A valid advert. None always means that the advert does not say."""

    external_id: str
    source_url: str | None
    requisition_id: str | None
    title: str
    normalized_title: str
    company_name: str
    normalized_company: str
    locations: tuple[Location, ...]
    employment_type: str | None
    workplace_type: str | None
    salary_min: Decimal | None
    salary_max: Decimal | None
    salary_currency: str | None
    salary_interval: str | None
    salary_basis: str | None
    posted_at: datetime | None
    posted_at_basis: str | None
    description_text: str | None

    def content_hash(self) -> str:
        """Hash what the advert says. Its address and derived values are left out: they are not news about the job."""
        skipped = {"external_id", "source_url", "requisition_id", "normalized_title", "normalized_company"}
        content = {f.name: getattr(self, f.name) for f in fields(self) if f.name not in skipped}
        content["locations"] = [location.raw_text for location in self.locations]
        return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


@dataclass(frozen=True)
class Reject:
    """A record that cannot be loaded, with a reason that never quotes its content."""

    bronze_record_id: str
    stage: str
    error_class: str
    error_message: str


class RecordError(Exception):
    """A record breaks the contract. The message names fields and rules, never values."""

    def __init__(self, stage: str, message: str) -> None:
        super().__init__(message)
        self.stage = stage


@dataclass(frozen=True)
class NormalizedRecord:
    """An advert together with the raw record it came from."""

    bronze_record_id: str
    listing: Listing


def normalize_batch(
    records: Iterable[RawRecord], normalize: Callable[[Mapping[str, object]], Listing]
) -> tuple[list[NormalizedRecord], list[Reject]]:
    """Split a batch into adverts and rejects. Every record ends up in exactly one of them."""
    accepted: list[NormalizedRecord] = []
    rejects: list[Reject] = []
    first_position: dict[str, int] = {}
    for position, record in enumerate(records, start=1):
        try:
            listing = normalize(record.payload)
            if earlier := first_position.get(listing.external_id):
                raise RecordError("validate", f"same advert as record {earlier} of this batch")
        except RecordError as error:
            rejects.append(Reject(record.bronze_record_id, error.stage, type(error).__name__, str(error)))
            continue
        first_position[listing.external_id] = position
        accepted.append(NormalizedRecord(record.bronze_record_id, listing))
    return accepted, rejects


# --- CSV -----------------------------------------------------------------------------

CSV_COLUMNS = (
    "title", "company", "url", "external_id", "requisition_id", "locations", "employment_type", "workplace_type",
    "salary_min", "salary_max", "salary_currency", "salary_interval", "posted_at", "description",
)  # fmt: skip


def normalize_csv(payload: Mapping[str, object]) -> Listing:
    """Validate one CSV row and report everything that is wrong with it at once."""
    if "_cells" in payload:
        raise RecordError("parse", "the number of fields differs from the header; check quotes and commas")
    problems: list[str] = []

    def read[T](column: str, parse: Callable[[str], T], required: bool = False) -> T | None:
        text = str(payload.get(column) or "")
        try:
            if "\0" in text:
                raise ValueError("contains a NUL character")
            text = _lines(text) if column == "description" else _one_line(text)
            if len(text) > _MAX_LENGTH.get(column, len(text)):
                raise ValueError(f"longer than {_MAX_LENGTH[column]} characters")
            if required and not text:
                raise ValueError("required")
            return parse(text) if text else None
        except ValueError as error:
            problems.append(f"{column}: {error}")
            return None

    title = read("title", _with_key(normalize_title), required=True)
    company = read("company", _with_key(normalize_company), required=True)
    url = read("url", _link)
    explicit_id = read("external_id", str)
    minimum, maximum = read("salary_min", _amount), read("salary_max", _amount)
    currency, interval = read("salary_currency", _currency), read("salary_interval", _one_of(tuple(SALARY_INTERVALS)))
    posted = read("posted_at", _day)
    requisition_id = read("requisition_id", str)
    locations = read("locations", _locations)
    employment_type = read("employment_type", _one_of(EMPLOYMENT_TYPES))
    workplace_type = read("workplace_type", _one_of(WORKPLACE_TYPES))
    description = read("description", str)

    if not payload.get("url") and not payload.get("external_id"):
        problems.append("url: required when external_id is empty")
    # Rules across fields, once each field is fine by itself, so that one mistake gives one message.
    if not problems:
        problems += _salary_problems(minimum, maximum, currency, interval)
    external_id = explicit_id or (hashlib.sha256(url[1].encode()).hexdigest() if url else None)
    if problems or title is None or company is None or external_id is None:
        raise RecordError("validate", "; ".join(problems) or "url: required when external_id is empty")

    has_salary = minimum is not None or maximum is not None
    return Listing(
        external_id=external_id,
        source_url=url[0] if url else None,
        requisition_id=requisition_id,
        title=title[0],
        normalized_title=title[1],
        company_name=company[0],
        normalized_company=company[1],
        locations=locations or (),
        employment_type=employment_type,
        workplace_type=workplace_type,
        salary_min=minimum,
        salary_max=maximum,
        salary_currency=currency if has_salary else None,
        salary_interval=interval if has_salary else None,
        salary_basis="structured" if has_salary else None,
        posted_at=posted,
        posted_at_basis="first_published" if posted else None,
        description_text=description,
    )


def _salary_problems(
    minimum: Decimal | None, maximum: Decimal | None, currency: str | None, interval: str | None
) -> list[str]:
    highest = max((v for v in (minimum, maximum) if v is not None), default=None)
    if highest is None:
        return []
    if currency is None or interval is None:
        return ["salary_currency and salary_interval: required with a salary"]
    if minimum is not None and maximum is not None and minimum > maximum:
        return ["salary_min: above salary_max"]
    if highest * SALARY_INTERVALS[interval] >= _MAX_ANNUAL_SALARY:
        return ["salary_max: implausibly high for its interval"]
    return []


# --- values --------------------------------------------------------------------------


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _lines(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def _with_key(normalize: Callable[[str], str]) -> Callable[[str], tuple[str, str]]:
    def parse(text: str) -> tuple[str, str]:
        return text, _indexable(normalize(text))

    return parse


def _indexable(key: str) -> str:
    if len(key.encode()) > _MAX_INDEXED_BYTES:  # some characters grow when normalized
        raise ValueError("too long after normalization")
    return key


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def normalize_company(name: str) -> str:
    """Reduce a company name to its matching key: no case, punctuation or legal form."""
    text = re.sub(r"[.'’]", "", _fold(name).replace("&", " and "))
    words = re.findall(r"\w+", text)
    while len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words) or _one_line(_fold(name))


def normalize_title(title: str) -> str:
    """Reduce a title to its matching key: no case or punctuation, abbreviations expanded."""
    words = re.findall(r"[\w+#]+", _fold(title))
    return " ".join(_TITLE_ABBREVIATIONS.get(word, word) for word in words) or _one_line(_fold(title))


def _link(text: str) -> tuple[str, str]:
    """Return the link as given and its canonical form, which identifies the advert."""
    try:
        parts = urlsplit(text)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("not a valid link") from None
    if parts.scheme.lower() not in ("http", "https") or not host or " " in text:
        raise ValueError("not a valid http or https link")
    if parts.username is not None or parts.password is not None:
        raise ValueError("must not contain a login")
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in _TRACKING_PARAMETERS
    ]
    address = host + (f":{port}" if port not in (None, 80, 443) else "")
    return text, f"{address}{parts.path.rstrip('/')}" + (f"?{urlencode(query)}" if query else "")


def _amount(text: str) -> Decimal:
    # Separators are refused, because 1,200 and 1.200 mean different amounts in different countries.
    if not re.fullmatch(r"[0-9]{1,10}(\.[0-9]{1,2})?", text):
        raise ValueError("must be a plain number such as 85000 or 42.50")
    return Decimal(text).quantize(Decimal("0.01"))


def _currency(text: str) -> str:
    if not re.fullmatch(r"[A-Za-z]{3}", text):
        raise ValueError("must be a three-letter code such as USD")
    return text.upper()


def _day(text: str) -> datetime:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        raise ValueError("must be a date such as 2026-01-31")
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise ValueError("no such date") from None
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _one_of(allowed: tuple[str, ...]) -> Callable[[str], str]:
    def parse(text: str) -> str:
        value = re.sub(r"[\s_-]+", "_", text.lower())
        value = {"on_site": "onsite"}.get(value, value)
        if value not in allowed:
            raise ValueError(f"must be one of {', '.join(allowed)}")
        return value

    return parse


def _locations(text: str) -> tuple[Location, ...]:
    found: dict[str, Location] = {}
    for part in filter(None, map(_one_line, text.split(";"))):
        if len(part) > _MAX_LOCATION_LENGTH:
            raise ValueError(f"an entry is longer than {_MAX_LOCATION_LENGTH} characters")
        location = _location(part)
        found.setdefault(location.location_key, location)
    if len(found) > _MAX_LOCATIONS:
        raise ValueError(f"more than {_MAX_LOCATIONS} entries")
    return tuple(found.values())


def _location(text: str) -> Location:
    """Parse "City, Region, CC". Anything else is kept as text, because "Austin, TX" could name a state or a country."""
    parts = [part.strip() for part in text.split(",")]
    if len(parts) == 3 and all(parts) and re.fullmatch(r"[A-Za-z]{2}", parts[2]):
        city, region, country = parts[0], parts[1], parts[2].upper()
        key = _indexable("|".join(_fold(value) for value in (country, region, city)))
        return Location(key, text, city, region, country)
    return Location(_indexable(f"||{_fold(text)}"), text)
