"""Configuration files are strict, versioned by content, and never leak values in errors."""
from __future__ import annotations

import shutil

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from automation_engine.core.config import CONFIG_FILES, Preferences, Scoring, content_hash, load_config
from automation_engine.core.errors import ConfigurationError
from automation_engine.core.settings import PROJECT_ROOT

CONFIG = PROJECT_ROOT / "config"


@pytest.fixture
def folder(tmp_path):
    for path in CONFIG.glob("*.yaml"):
        if path.name == "scoring.yaml" or ".sample." in path.name:
            shutil.copy(path, tmp_path)
    return tmp_path


@pytest.mark.parametrize("name", CONFIG_FILES)
def test_shipped_files_are_valid(folder, name):
    assert load_config(folder, name).is_sample == (name != "scoring")


@pytest.mark.parametrize("name", ["preferences", "profile"])
def test_shipped_personal_files_are_labelled_as_samples(folder, name):
    assert (folder / f"{name}.sample.yaml").read_text(encoding="utf-8").startswith("# SAMPLE DATA.")


def test_own_file_replaces_the_sample(folder):
    shutil.copy(folder / "profile.sample.yaml", folder / "profile.yaml")
    assert not load_config(folder, "profile").is_sample


def test_layout_and_comments_do_not_create_a_version_but_values_do(folder):
    before = load_config(folder, "scoring")
    values = yaml.safe_load(before.path.read_text(encoding="utf-8"))
    before.path.write_text("# rewritten\n" + yaml.safe_dump(dict(reversed(values.items()))), encoding="utf-8")
    assert load_config(folder, "scoring").content_hash == before.content_hash
    values["overall"]["preference"] = 0.6
    before.path.write_text(yaml.safe_dump(values), encoding="utf-8")
    assert load_config(folder, "scoring").content_hash != before.content_hash


@pytest.mark.parametrize("name,old,new,message", [
    ("scoring", "assumed_proficiency: 2", "assumed_proficiency: 5", "assumed_proficiency"),
    ("scoring", "no_evidence_factor: 0.5", "no_evidence_factr: 0.5", "no_evidence_factr"),
    ("scoring", "{preference: 0.5, qualification: 0.5}", "{preference: 0, qualification: 0}", "above 0"),
    ("scoring", "required: 1.0", "required: -1", "importance.required"),
    ("scoring", "required: 1.0", "required: .nan", "importance.required"),
    ("preferences", "remote: 1.0", "remote: 1.5", "workplace_type"),
    ("preferences", "remote: 1.0", "at_home: 1.0", "workplace_type"),
    ("preferences", "minimum: 50000", "minimum: 200000", "minimum must be below target"),
    ("profile", "skill: sql", "skill: python", "skills listed twice: python"),
    ("scoring", "overall:", "overall: [", "not valid YAML"),
])
def test_invalid_files_are_refused_with_the_reason(folder, name, old, new, message):
    path = load_config(folder, name).path
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ConfigurationError, match=message):
        load_config(folder, name)


def test_errors_do_not_contain_the_values(folder):
    path = folder / "preferences.sample.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("target: 100000", "target: -98765"), encoding="utf-8")
    with pytest.raises(ConfigurationError) as caught:
        load_config(folder, "preferences")
    assert "salary.target" in str(caught.value) and "98765" not in str(caught.value)


def test_missing_and_empty_files_are_errors(tmp_path):
    with pytest.raises(ConfigurationError, match="Neither"):
        load_config(tmp_path, "profile")
    (tmp_path / "scoring.yaml").write_text("")
    with pytest.raises(ConfigurationError, match="invalid"):
        load_config(tmp_path, "scoring")


@given(st.dictionaries(st.sampled_from(["role_category", "company", "title"]), st.floats(0, 1e6), min_size=1))
def test_preferences_need_at_least_one_positive_weight(weights):
    data = {name: {"weight": weight, "scores": {"x": 1}} for name, weight in weights.items()}
    if sum(weights.values()) > 0:
        assert content_hash(Preferences.model_validate(data)) == content_hash(Preferences.model_validate(dict(reversed(data.items()))))
    else:
        with pytest.raises(ValueError, match="above 0"):
            Preferences.model_validate(data)


def test_scoring_has_no_hidden_defaults():
    assert all(field.is_required() for field in Scoring.model_fields.values())
