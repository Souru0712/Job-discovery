"""Business configuration in YAML: what the user wants, what they can do, and how scores are weighted.

Each file becomes an immutable version in PostgreSQL, so a stored score always points at the exact values behind it.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from automation_engine.core.errors import ConfigurationError

Weight = Annotated[float, Field(ge=0, allow_inf_nan=False)]
Share = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Money = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Proficiency = Annotated[int, Field(ge=1, le=4)]  # 1 beginner, 2 intermediate, 3 advanced, 4 expert
Key = Annotated[str, Field(pattern=r"^[a-z0-9_]+$")]
Currency = Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
WorkplaceType = Literal["remote", "hybrid", "onsite"]
EmploymentType = Literal["full_time", "part_time", "contract", "temporary", "internship"]
Seniority = Literal["intern", "entry", "mid", "senior", "staff", "principal", "manager"]


class _Model(BaseModel):
    # Unknown keys are errors, so a typo cannot silently fall back to a default. Inputs stay out of error messages.
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


def _require_positive_sum(weights: dict[str, float]) -> None:
    if sum(weights.values()) <= 0:
        raise ValueError(f"at least one of these weights must be above 0: {', '.join(weights)}")


# --- preferences.yaml ----------------------------------------------------------------


class ScoredValues[T](_Model):
    """A preference: its weight, and a score from 0 to 1 for each acceptable value. Unlisted values score 0."""

    weight: Weight
    scores: Annotated[dict[T, Share], Field(min_length=1)]


class SalaryPreference(_Model):
    """Scores 0 at or below minimum, 1 at or above target, and linearly between."""

    weight: Weight
    currency: Currency
    minimum: Money
    target: Money

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.minimum >= self.target:
            raise ValueError("minimum must be below target")
        return self


class AllowedValues[T](_Model):
    """A hard filter: a job with another value is excluded."""

    allowed: Annotated[list[T], Field(min_length=1)]
    on_unknown: Literal["keep", "exclude"] = "keep"


class MinimumSalary(_Model):
    """A hard filter on the advertised annual maximum."""

    currency: Currency
    annual: Money
    on_unknown: Literal["keep", "exclude"] = "keep"


class HardFilters(_Model):
    """Conditions that exclude a job whatever its score."""

    workplace_type: AllowedValues[WorkplaceType] | None = None
    employment_type: AllowedValues[EmploymentType] | None = None
    seniority: AllowedValues[Seniority] | None = None
    minimum_salary: MinimumSalary | None = None
    excluded_companies: list[str] = []


class Preferences(_Model):
    """What the user wants. Every dimension is optional; an omitted one does not influence the score."""

    role_category: ScoredValues[Key] | None = None
    title: ScoredValues[str] | None = None
    location: ScoredValues[str] | None = None
    workplace_type: ScoredValues[WorkplaceType] | None = None
    employment_type: ScoredValues[EmploymentType] | None = None
    seniority: ScoredValues[Seniority] | None = None
    company: ScoredValues[str] | None = None
    salary: SalaryPreference | None = None
    hard_filters: HardFilters = HardFilters()

    @model_validator(mode="after")
    def _has_weight(self) -> Self:
        dimensions = {name: value.weight for name, value in self if isinstance(value, ScoredValues | SalaryPreference)}
        if not dimensions:
            raise ValueError("at least one preference is required")
        _require_positive_sum(dimensions)
        return self


# --- profile.yaml --------------------------------------------------------------------


class ProfileSkill(_Model):
    """One claimed skill."""

    skill: Key
    proficiency: Proficiency
    years: Annotated[float, Field(ge=0, le=60)] | None = None
    evidence: str | None = None


class Profile(_Model):
    """What the user can do."""

    total_experience_years: Annotated[float, Field(ge=0, le=60)] | None = None
    skills: Annotated[list[ProfileSkill], Field(min_length=1)]

    @model_validator(mode="after")
    def _unique_skills(self) -> Self:
        keys = [s.skill for s in self.skills]
        if duplicates := sorted({k for k in keys if keys.count(k) > 1}):
            raise ValueError(f"skills listed twice: {', '.join(duplicates)}")
        return self


# --- scoring.yaml --------------------------------------------------------------------


class OverallWeights(_Model):
    """Split between the two scores."""

    preference: Weight
    qualification: Weight


class QualificationWeights(_Model):
    """Parts of the qualification score."""

    skills: Weight
    experience_years: Weight


class ImportanceWeights(_Model):
    """How much a skill counts, by how the advert asks for it."""

    required: Weight
    unspecified: Weight
    preferred: Weight


class Scoring(_Model):
    """How evidence becomes a score. Nothing has a default: every number must be visible in the file."""

    overall: OverallWeights
    qualification: QualificationWeights
    importance: ImportanceWeights
    assumed_proficiency: Proficiency
    no_evidence_factor: Share

    @model_validator(mode="after")
    def _has_weights(self) -> Self:
        for group in (self.overall, self.qualification, self.importance):
            _require_positive_sum(dict(group))
        return self


# --- loading -------------------------------------------------------------------------

CONFIG_FILES: dict[str, type[_Model]] = {"preferences": Preferences, "profile": Profile, "scoring": Scoring}


@dataclass(frozen=True)
class LoadedConfig:
    """Validated content with the identity it is stored under."""

    path: Path
    content: _Model
    content_hash: str
    is_sample: bool


def content_hash(content: BaseModel) -> str:
    """Hash the validated values, so comments, key order and layout do not create a new version."""
    canonical = json.dumps(content.model_dump(mode="json"), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def load_config(directory: Path, name: str) -> LoadedConfig:
    """Load <name>.yaml, or the labelled sample when the user has not written their own."""
    path = directory / f"{name}.yaml"
    is_sample = not path.exists()
    if is_sample:
        path = directory / f"{name}.sample.yaml"
    if not path.exists():
        raise ConfigurationError(f"Neither {name}.yaml nor {name}.sample.yaml exists in {directory}")
    try:
        content = CONFIG_FILES[name].model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        raise ConfigurationError(f"{path.name} is not valid YAML{f', line {mark.line + 1}' if mark else ''}") from None
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'file'}: {e['msg']}" for e in error.errors())
        raise ConfigurationError(f"{path.name} is invalid: {problems}") from None
    return LoadedConfig(path, content, content_hash(content), is_sample)
