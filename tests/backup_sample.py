"""A small synthetic system for backup tests: a database with rows in every table, Bronze files, private configuration and a Git repository."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from automation_engine.core import encryption
from automation_engine.core.settings import Settings, get_settings
from automation_engine.storage.backup_folder import BackupFolder
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.job_search import flows, ingest

SOURCE = "csv:manual"
MARK = "Zaphod"  # in every kind of content, so that a search shows whether something is readable
HEADER = "title,company,url,locations,description\n"
APPROVED_SOURCE = f"""
INSERT INTO job_sources (source_key, source_type, lists_all_open) VALUES ('{SOURCE}', 'csv', false);
INSERT INTO source_permission_assessments (job_source_id, assessed_by, assessed_on, terms_url, automated_access, data_retention, decision, rationale, review_due_on)
    SELECT job_source_id, 'Sample Person', current_date, 'sample data', 'permitted', 'permitted', 'approved', 'test', current_date + 90 FROM job_sources;
UPDATE job_sources SET is_enabled = true;"""

# Text that breaks careless copying: quotes, line ends, tabs, backslashes, separators, empty against missing, other alphabets.
ODD = f"""{MARK} "quoted" 'single' back\\slash \\N \\. , ; | tab\there
next line\r\nand 漢字 é 🚀"""
REST = """
INSERT INTO pipeline_tasks (run_id, task_name, status, finished_at) SELECT min(run_id), 'sample', 'skipped', now() FROM pipeline_runs;
INSERT INTO role_categories (role_category_key, display_name) VALUES ('sample', 'Sample');
INSERT INTO skills (skill_key, display_name, category) VALUES ('python', 'Python', 'language');
INSERT INTO profile_versions (content_hash, is_sample) VALUES (repeat('a', 64), true);
INSERT INTO user_skills (profile_version_id, skill_id, proficiency, years, evidence) SELECT profile_version_id, skill_id, 2, 1.5, %(odd)s FROM profile_versions, skills;
INSERT INTO preference_versions (content_hash, is_sample, config) VALUES (repeat('a', 64), true, jsonb_build_object('text', %(odd)s::text, 'n', 1.10, 'list', '[1, null]'::jsonb));
INSERT INTO scoring_config_versions (content_hash, config) VALUES (repeat('a', 64), '{}');
INSERT INTO job_skills (job_id, skill_id, snapshot_id, importance, matched_text, ruleset_version)
    SELECT job_id, skill_id, primary_snapshot_id, 'required', '', 1 FROM job_listings, skills;
INSERT INTO job_match_candidates (source_listing_id, candidate_job_id, method, score, matcher_version)
    SELECT min(source_listing_id), min(job_id), 'fuzzy', 0.1235, 1 FROM source_listings;
INSERT INTO job_evaluations (job_id, snapshot_id, profile_version_id, preference_version_id, scoring_config_version_id, ruleset_version, run_id, filter_outcome,
        preference_score, preference_coverage, qualification_score, qualification_coverage, preference_weight, qualification_weight, overall_score)
    SELECT j.job_id, j.primary_snapshot_id, p.profile_version_id, f.preference_version_id, s.scoring_config_version_id, 1, (SELECT min(run_id) FROM pipeline_runs), 'passed', 80, 1, 60, 1, 0.5, 0.5, 70
    FROM job_listings j, profile_versions p, preference_versions f, scoring_config_versions s LIMIT 1;
INSERT INTO job_evaluation_details SELECT evaluation_id, 'preference', 'salary', 'met', 1, 1, %(odd)s FROM job_evaluations;
INSERT INTO skill_gap_assessments SELECT evaluation_id, skill_id, 'required', 2, false, 2, true, 'met', 1, 1 FROM job_evaluations, skills;
INSERT INTO resumes (label, version_number, file_path, file_sha256, notes) VALUES ('sample', 1, 'sample/resume.pdf', repeat('b', 64), %(odd)s);
INSERT INTO pipeline_metrics (run_id, metric_key, value, unit) SELECT min(run_id), 'sample', v, 's' FROM pipeline_runs, unnest(ARRAY[0.1, 1e-300, 'NaN', '-Infinity', 1.0000000000000002]::float8[]) v GROUP BY v;
INSERT INTO data_quality_results (run_id, check_name, layer, dataset, severity, status, rows_checked, rows_failed) SELECT min(run_id), 'c', 'silver', 'd', 'warn', 'passed', 1, 0 FROM pipeline_runs;
INSERT INTO ai_invocations (occurred_at, purpose, tool, notes) VALUES ('2026-01-01 01:02:03.456789+05:30', 'sample', 'sample', %(odd)s);
"""


def csv(name: str, rows: int = 3, broken: int = 1) -> str:
    """Return synthetic adverts, some of them without a title, which are rejected."""
    good = "".join(f"{name} Engineer {i},{MARK} Company,https://example.com/{name}/{i},{MARK} City; Remote,{MARK} text {i}\n" for i in range(rows))
    return HEADER + good + "".join(f",{MARK},https://example.com/{name}/broken{i},,\n" for i in range(broken))


def import_csv(settings: Settings, text: str, folder: Path) -> None:
    """Import adverts the way the command line does."""
    file = folder / "import.csv"
    file.write_text(text, encoding="utf-8")
    with ingest.pipeline_connection(settings) as conn:
        result = flows.import_csv(conn, settings.data_dir, SOURCE, file)
        assert result.loaded and not result.recovered.problems
    file.unlink()


def git(repository: Path, *arguments: str) -> None:
    identity = ["-c", "user.name=Sample Person", "-c", "user.email=sample@example.com", "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false"]
    subprocess.run(["git", "-C", str(repository), *identity, *arguments], check=True, capture_output=True)


def make_repository(path: Path) -> Path:
    """Create a repository with two commits."""
    path.mkdir()
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", str(path)], check=True, capture_output=True)
    for number in (1, 2):
        (path / "code.txt").write_text(f"{MARK} version {number}\n", encoding="utf-8")
        git(path, "add", "code.txt")
        git(path, "commit", "--quiet", "-m", f"commit {number}")
    for file in (path / ".git").rglob("*"):  # Git writes read-only files, which Windows does not delete with their folder
        file.chmod(0o777)
    return path


def make_system(database: str, base: Path, all_tables: bool = True) -> Settings:
    """Fill a migrated temporary database and a folder with synthetic data."""
    settings = get_settings().model_copy(update={"db_name": database, "data_dir": base / "data", "config_dir": base / "config", "log_dir": base / "logs"})
    with connect(settings, Role.APP) as conn:
        conn.execute(APPROVED_SOURCE)
    settings.data_dir.mkdir(parents=True)
    import_csv(settings, csv("first"), base)
    import_csv(settings, csv("second"), base)
    settings.config_dir.mkdir()
    (settings.config_dir / "profile.yaml").write_text(f"sample: {MARK}\n", encoding="utf-8")
    if all_tables:
        with connect(settings, Role.OWNER) as conn, conn.cursor() as cursor:
            for statement in REST.strip().split(";\n"):
                cursor.execute(statement, {"odd": ODD})
            app = cursor.execute("INSERT INTO applications (job_id) SELECT min(job_id) FROM job_listings RETURNING application_id").fetchone()[0]
            cursor.execute("INSERT INTO application_events (application_id, event_type, new_status, occurred_at, event_source, notes) VALUES (%s, 'status_change', 'saved', now(), 'user', %s)", (app, ODD))
    return settings


def new_folder(root: Path, kind: str = "local", keys: int = 2) -> tuple[BackupFolder, list]:
    """Prepare a backup folder with throwaway keys."""
    pairs = [encryption.new_key_file() for _ in range(keys)]
    return BackupFolder.initialize(root, kind, [public for public, _ in pairs]), [encryption.parse_private_key(text) for _, text in pairs]


def file_contents(root: Path) -> dict[str, bytes]:
    """Return every file below a folder, for comparing two moments."""
    return {Path(folder, name).relative_to(root).as_posix(): Path(folder, name).read_bytes() for folder, _, names in os.walk(root) for name in names if name != ".lock"}


def readable_files(root: Path) -> list[str]:
    """Return every file of a backup folder that holds content without being encrypted."""
    allowed = {"backup-folder.json", "backup.json"}
    return [name for name, data in file_contents(root).items()
            if MARK.encode() in data or not (data.startswith(b"age-encryption.org/v1\n") or Path(name).name in allowed or name.startswith("events/"))]
