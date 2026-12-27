"""Invented records for the backup exercise: every table, several batches, histories. No real person, company, job or source.

Labels that make it recognizable in every copy: companies are called "Fictional ...", links lead to example.com, sources are
called "synthetic-...", and texts start with "SYNTHETIC". The scores are invented too, because no scoring exists yet.
"""
from __future__ import annotations

import csv
import hashlib
import json
import random
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

from automation_engine.core.config import content_hash, load_config
from automation_engine.core.errors import EngineError
from automation_engine.core.settings import PROJECT_ROOT, Settings
from automation_engine.processing.listings import CSV_COLUMNS
from automation_engine.storage import fingerprint, sources
from automation_engine.storage.database import Role, connect
from automation_engine.workflows.job_search import flows, ingest, recovery

BOARD, REFERRALS, REFUSED = "csv:synthetic-board", "csv:synthetic-referrals", "csv:synthetic-refused"
LABEL = "SYNTHETIC"
# Text that careless copying breaks: quotes, tabs, backslashes, the null mark of COPY, other alphabets.
ODD = f"{LABEL} \"quoted\" 'single' back\\slash \\N ; tab\there\nnext line 漢字 é 🚀"

COMPANIES = [f"Fictional {first} {second}" for first in ("Amber", "Cobalt", "Dizzy", "Granite", "Imaginary", "Lunar", "Paper", "Velvet") for second in ("Badger", "Cactus", "Dolphin", "Kettle", "Lantern", "Penguin", "Turnip")]
TITLES = {"data_engineer": "Data Engineer", "analytics_engineer": "Analytics Engineer", "data_analyst": "Data Analyst"}
CITIES = ("Sampleville, Testland, US", "Mockford, Testland, US", "Port Placeholder, Demoshire, GB", "Remote")
SKILLS = {"python": ("Python", "language"), "sql": ("SQL", "language"), "apache_spark": ("Apache Spark", "processing"), "docker": ("Docker", "platform"), "airflow": ("Airflow", "orchestration"), "dbt": ("dbt", "transformation")}
WEIGHTS = {"required": 1.0, "unspecified": 0.7, "preferred": 0.3}
WORDS = ["pipeline", "table", "lantern", "batch", "window", "turnip", "schema", "report", "ledger", "kettle", "query", "partition", "metric", "badger", "review", "contract"]
PATHS = (  # each is a legal way through the statuses of an application
    ("saved",), ("saved", "resume_prepared"), ("saved", "resume_prepared", "applied"), ("applied", "rejected"), ("saved", "applied", "interview"),
    ("saved", "resume_prepared", "applied", "interview", "offer"), ("saved", "applied", "interview", "rejected"), ("applied", "withdrawn"), ("saved", "not_pursued"), ("saved", "closed"),
)  # fmt: skip


def advert(source: str, number: int, revision: int = 0) -> dict[str, object]:
    """Return one advert. The same arguments always give the same advert; another revision changes pay and text."""
    fixed, varied = random.Random(f"{source}/{number}"), random.Random(f"{source}/{number}/{revision}")
    skills = fixed.sample(sorted(SKILLS), 3)
    low = varied.randrange(60, 140) * 1000
    text = f"{LABEL} ADVERT {number}, revision {revision}. Needs {', '.join(SKILLS[s][0] for s in skills)}.\n" + " ".join(varied.choices(WORDS, k=120))
    has_salary = number % 5 != 0  # many real adverts give no pay, which must survive a restore as "unknown"
    return {
        "title": f"{fixed.choice(('', 'Senior ', 'Junior '))}{fixed.choice(list(TITLES.values()))}", "company": fixed.choice(COMPANIES),
        "url": f"https://example.com/{source.split(':')[1]}/{number}", "external_id": "", "requisition_id": f"SYN-{number}", "locations": "; ".join(fixed.sample(CITIES, 2)),
        "employment_type": fixed.choice(("full_time", "contract", "")), "workplace_type": fixed.choice(("remote", "hybrid", "onsite", "")),
        "salary_min": low if has_salary else "", "salary_max": low + 20_000 if has_salary else "", "salary_currency": "USD" if has_salary else "", "salary_interval": "year" if has_salary else "",
        "posted_at": f"2026-{fixed.randrange(10, 13)}-{fixed.randrange(1, 28):02}", "description": text + ("\n" + ODD if number % 50 == 0 else ""),
    }  # fmt: skip


def fill(settings: Settings, work: Path) -> dict[str, int]:
    """Fill an empty, migrated database and its folders. Return the number of rows per table."""
    settings.config_dir.mkdir(parents=True)
    for name in ("profile", "preferences"):  # always the samples, never files that the user wrote
        shutil.copyfile(PROJECT_ROOT / "config" / f"{name}.sample.yaml", settings.config_dir / f"{name}.yaml")
    shutil.copyfile(PROJECT_ROOT / "config" / "scoring.yaml", settings.config_dir / "scoring.yaml")
    settings.data_dir.mkdir(parents=True)
    with connect(settings, Role.APP) as conn:
        if conn.execute("SELECT EXISTS (SELECT 1 FROM job_sources)").fetchone() != (False,):
            raise EngineError(f"{settings.db_name} is not empty")
        _register_sources(conn)
    _import_batches(settings, work)
    with connect(settings, Role.APP) as conn, conn.cursor() as cursor:
        _describe_jobs(cursor)
        versions = _add_versions(cursor, settings)
        for days_ago, version in zip((30, 10), versions, strict=True):
            _evaluate(cursor, *version, datetime.now(UTC) - timedelta(days=days_ago))
        _apply(cursor)
        _monitor(cursor)
    return check(settings)


def check(settings: Settings) -> dict[str, int]:
    """Return the rows per table, or explain what is wrong with the synthetic system."""
    with connect(settings, Role.OWNER) as conn:
        rows = {name: table["rows"] for name, table in fingerprint.contents(conn).items()}
        problems = [f"table {name} is empty" for name, count in rows.items() if not count] + fingerprint.numbering_problems(conn)
    with ingest.pipeline_connection(settings) as conn:
        problems += recovery.verify(conn, settings.data_dir)[1]
    if problems:
        raise EngineError(f"The synthetic system is not usable: {'; '.join(problems)}")
    return rows


def _register_sources(conn: psycopg.Connection) -> None:
    today = datetime.now(UTC).date()
    for key in (BOARD, REFERRALS, REFUSED):
        sources.add(conn, key, "csv", lists_all_open=False)
        source = sources.find(conn, key)
        decision = "rejected" if key == REFUSED else "approved"
        finding = "prohibited" if key == REFUSED else "permitted"
        # Nobody read any terms: this source does not exist. Real assessments are made by a person (ADR-012).
        sources.record_assessment(conn, source.job_source_id, {
            "assessed_by": "Synthetic Person", "assessed_on": today, "terms_url": "synthetic data, no terms exist", "terms_version": None, "automated_access": finding, "data_retention": finding,
            "conditions": None, "decision": decision, "rationale": f"{LABEL}: invented source for the backup exercise", "review_due_on": today + timedelta(days=90),
        })  # fmt: skip
        sources.set_enabled(conn, source.job_source_id, decision == "approved")


def _import_batches(settings: Settings, work: Path) -> None:
    """Import through the real pipeline: new, changed, rejected, unchanged and unreadable files."""
    first = [advert(BOARD, n) for n in range(500)]
    second = [advert(BOARD, n, revision=int(n % 7 == 0)) for n in range(560)]
    third = [advert(BOARD, n, revision=2 * int(n % 14 == 0)) for n in range(600)]
    broken: list[dict[str, object]] = [advert(BOARD, 9000 + n) | {"title": ""} for n in range(6)]
    files = [(BOARD, first + broken), (REFERRALS, [advert(REFERRALS, n) for n in range(150)]), (BOARD, second), (BOARD, second), (BOARD, third + broken[:2]), (REFERRALS, None)]
    for source, adverts in files:
        path = work / "synthetic.csv"
        with path.open("w", encoding="utf-8", newline="") as file:
            if adverts is None:
                file.write('title,company,url\n"no closing quote,Fictional Paper Badger,https://example.com/broken\n')
            else:
                writer = csv.DictWriter(file, CSV_COLUMNS)
                writer.writeheader()
                writer.writerows(adverts)
        try:
            with ingest.pipeline_connection(settings) as conn:
                flows.import_csv(conn, settings.data_dir, source, path)
        except EngineError:
            if adverts is not None:  # only the unreadable file may fail; its failed batch belongs to the data
                raise
        finally:
            path.unlink()


def _describe_jobs(cursor: psycopg.Cursor) -> None:
    """Add categories and skills, and merge one pair of duplicates."""
    cursor.executemany("INSERT INTO role_categories (role_category_key, display_name) VALUES (%s, %s)", TITLES.items())
    cursor.execute("UPDATE job_listings j SET role_category_key = r.role_category_key FROM role_categories r WHERE j.title LIKE '%' || r.display_name")
    cursor.executemany("INSERT INTO skills (skill_key, display_name, category) VALUES (%s, %s, %s)", [(key, *value) for key, value in SKILLS.items()])
    cursor.execute("""
        INSERT INTO job_skills (job_id, skill_id, snapshot_id, importance, min_proficiency, min_years, matched_text, ruleset_version)
        SELECT j.job_id, k.skill_id, s.snapshot_id, (ARRAY['required', 'preferred', 'unspecified'])[1 + (j.job_id + k.skill_id) % 3],
            CASE WHEN j.job_id % 2 = 0 THEN 1 + (j.job_id + k.skill_id) % 4 END, CASE WHEN j.job_id % 4 = 0 THEN 1.5 END, k.display_name, 1
        FROM job_listings j JOIN job_listing_snapshots s ON s.snapshot_id = j.primary_snapshot_id JOIN skills k ON split_part(s.description_text, E'\\n', 1) LIKE '%' || k.display_name || '%'""")
    cursor.execute("""
        INSERT INTO job_match_candidates (source_listing_id, candidate_job_id, method, score, features, matcher_version)
        SELECT l.source_listing_id, l.job_id - 1, 'fuzzy', 0.5 + (l.job_id % 50) / 100.0, '{"synthetic": true}', 1 FROM source_listings l WHERE l.job_id % 60 = 0""")
    cursor.execute("UPDATE job_match_candidates SET status = 'rejected', decided_by = 'user', decided_at = now() WHERE match_id % 3 = 0")
    cursor.execute("""
        UPDATE job_match_candidates m SET status = 'accepted', decided_by = 'user', decided_at = now(), previous_job_id = l.job_id
        FROM source_listings l WHERE l.source_listing_id = m.source_listing_id AND m.match_id = 1 RETURNING l.source_listing_id, l.job_id, m.candidate_job_id""")
    (listing, duplicate, survivor) = cursor.fetchone()
    cursor.execute("UPDATE source_listings SET job_id = %s WHERE source_listing_id = %s", (survivor, listing))
    cursor.execute("UPDATE job_listings SET merged_into_job_id = %s WHERE job_id = %s", (survivor, duplicate))


def _add_versions(cursor: psycopg.Cursor, settings: Settings) -> list[tuple[int, int, int]]:
    """Store the sample profile, preferences and scoring twice, the second time with changed values."""
    profile, preferences, scoring = (load_config(settings.config_dir, name).content for name in ("profile", "preferences", "scoring"))
    improved = [skill.model_copy(update={"proficiency": min(skill.proficiency + 1, 4)}) for skill in profile.skills]
    changed = (
        profile.model_copy(update={"total_experience_years": 3, "skills": improved}),
        preferences.model_copy(update={"salary": preferences.salary.model_copy(update={"target": 110_000})}),
        scoring.model_copy(update={"overall": scoring.overall.model_copy(update={"preference": 0.4, "qualification": 0.6})}),
    )
    versions = []
    for one_profile, one_preference, one_scoring in ((profile, preferences, scoring), changed):
        queries = (
            ("INSERT INTO profile_versions (content_hash, is_sample, total_experience_years) VALUES (%s, true, %s) RETURNING profile_version_id", one_profile, one_profile.total_experience_years),
            ("INSERT INTO preference_versions (content_hash, is_sample, config) VALUES (%s, true, %s) RETURNING preference_version_id", one_preference, one_preference.model_dump_json()),
            ("INSERT INTO scoring_config_versions (content_hash, config) VALUES (%s, %s) RETURNING scoring_config_version_id", one_scoring, one_scoring.model_dump_json()),
        )
        ids = tuple(cursor.execute(query, (content_hash(content), value)).fetchone()[0] for query, content, value in queries)
        cursor.executemany("INSERT INTO user_skills (profile_version_id, skill_id, proficiency, years, evidence) SELECT %s, skill_id, %s, %s, %s FROM skills WHERE skill_key = %s",
                           [(ids[0], skill.proficiency, skill.years, skill.evidence, skill.skill) for skill in one_profile.skills])
        versions.append(ids)
    return versions


def _evaluate(cursor: psycopg.Cursor, profile: int, preference: int, scoring: int, at: datetime) -> None:
    """Add one invented evaluation per job, with explanations and skill gaps whose numbers fit together."""
    run = cursor.execute("INSERT INTO pipeline_runs (flow_name, trigger_type, logical_date, status, started_at, finished_at, code_version) VALUES ('synthetic_evaluation', 'manual', %s, 'succeeded', %s, %s, 'synthetic') RETURNING run_id",
                         (at.date(), at, at + timedelta(seconds=9))).fetchone()[0]
    weights = cursor.execute("SELECT (config->'overall'->>'preference')::float, (config->'overall'->>'qualification')::float FROM scoring_config_versions WHERE scoring_config_version_id = %s", (scoring,)).fetchone()
    known = {skill: (level, evidence) for skill, level, evidence in cursor.execute("SELECT skill_id, proficiency, evidence FROM user_skills WHERE profile_version_id = %s", (profile,))}
    wanted: dict[int, list] = {}
    for job, *requirement in cursor.execute("SELECT job_id, skill_id, importance, min_proficiency FROM job_skills ORDER BY job_id, skill_id").fetchall():
        wanted.setdefault(job, []).append(requirement)
    details, gaps = [], []
    for job, snapshot, pay in cursor.execute("SELECT job_id, primary_snapshot_id, salary_max_annual FROM job_listings WHERE merged_into_job_id IS NULL ORDER BY job_id").fetchall():
        rows = [_gap(skill, importance, level, known.get(skill)) for skill, importance, level in wanted.get(job, [])]
        qualification = round(100 * sum(r[-2] * r[-1] for r in rows) / sum(r[-1] for r in rows), 2) if rows else None
        wish = round(100 * min(float(pay) / 160_000, 1), 2) if pay else None
        overall = round(wish * weights[0] + qualification * weights[1], 2) if wish is not None and qualification is not None else None
        evaluation = cursor.execute("""
            INSERT INTO job_evaluations (job_id, snapshot_id, profile_version_id, preference_version_id, scoring_config_version_id, ruleset_version, run_id, evaluated_at, filter_outcome,
                preference_score, preference_coverage, qualification_score, qualification_coverage, preference_weight, qualification_weight, overall_score)
            VALUES (%s, %s, %s, %s, %s, 1, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING evaluation_id""",
            (job, snapshot, profile, preference, scoring, run, at, ("passed", "excluded", "unknown")[job % 3], wish, 0 if wish is None else 0.6, qualification, 0 if qualification is None else 1, *weights, overall)).fetchone()[0]
        details += [(evaluation, "filter", "employment_type", "unknown" if job % 3 == 2 else "met", None, None, f"{LABEL} explanation"),
                    (evaluation, "preference", "salary", "unknown" if wish is None else "partial", None if wish is None else round(wish / 100, 4), 3, ODD if job % 100 == 0 else f"{LABEL} explanation")]
        gaps += [(evaluation, *row) for row in rows]
    cursor.executemany("INSERT INTO job_evaluation_details (evaluation_id, component, dimension, outcome, score, weight, explanation) VALUES (%s, %s, %s, %s, %s, %s, %s)", details)
    cursor.executemany("INSERT INTO skill_gap_assessments (evaluation_id, skill_id, importance, required_proficiency, is_level_assumed, user_proficiency, has_evidence, gap_type, credit, weight) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)", gaps)


def _gap(skill: int, importance: str, level: int | None, mine: tuple[int, str | None] | None) -> tuple:
    needed = level or 2
    own, evidence = mine or (None, None)
    kind, credit = "met", 1.0
    if own is None:
        kind, credit = "missing", 0.0
    elif own < needed:
        kind, credit = "insufficient_proficiency", round(own / needed * 0.9, 4)
    elif not evidence:
        kind, credit = "no_evidence", 0.5
    return skill, importance, needed, level is None, own, bool(evidence), kind, credit, WEIGHTS[importance]


def _apply(cursor: psycopg.Cursor) -> None:
    """Add resumes and applications with their events, including an interview, a correction and a second attempt."""
    resumes = [cursor.execute("INSERT INTO resumes (label, version_number, file_path, file_sha256, notes) VALUES ('synthetic', %s, %s, %s, %s) RETURNING resume_id",
                              (n, f"synthetic/resume-{n}.pdf", hashlib.sha256(f"{LABEL} {n}".encode()).hexdigest(), f"{LABEL}: no such file exists")).fetchone()[0] for n in (1, 2, 3)]
    jobs = [row[0] for row in cursor.execute("SELECT job_id FROM job_listings WHERE merged_into_job_id IS NULL ORDER BY job_id LIMIT 60").fetchall()]
    again = [job for n, job in enumerate(jobs) if PATHS[n % len(PATHS)][-1] == "rejected" and n != 3][:3]  # number 3 is corrected below, so it is still active
    for n, job in enumerate(jobs + again):
        path = PATHS[n % len(PATHS)] if n < len(jobs) else ("saved",)
        at = datetime.now(UTC) - timedelta(days=60 - n % 30, minutes=n)
        application = cursor.execute("INSERT INTO applications (job_id, resume_id) VALUES (%s, %s) RETURNING application_id", (job, resumes[n % 3] if len(path) > 1 else None)).fetchone()[0]
        events: list[tuple] = []
        for step, status in enumerate(path):
            events.append(("status_change", status, at + timedelta(days=3 * step), "user", None, {}, None))
            if status == "interview":
                events.append(("interview", None, at + timedelta(days=3 * step, hours=1), "user", at + timedelta(days=3 * step + 5), {"round": 1, "synthetic": True}, f"{LABEL} interview"))
        events.append(("note", None, at + timedelta(days=14), "user", None, {}, ODD if n % 10 == 0 else f"{LABEL} note {n}"))
        if n == 3:
            events.append(("status_change", "applied", at + timedelta(days=15), "correction", None, {}, f"{LABEL}: rejected by mistake"))
            events.append(("follow_up", None, at + timedelta(days=16), "system", at + timedelta(days=90), {}, None))
        for kind, status, occurred, origin, scheduled, extra, notes in events:
            cursor.execute("INSERT INTO application_events (application_id, event_type, new_status, occurred_at, event_source, scheduled_for, details, notes) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                           (application, kind, status, occurred, origin, scheduled, json.dumps(extra), notes))


def _monitor(cursor: psycopg.Cursor) -> None:
    """Add measurements and quality results of the imports, and one labelled row to the AI log."""
    cursor.execute("""INSERT INTO pipeline_metrics (run_id, metric_key, value, unit, labels)
        SELECT run_id, 'pipeline_duration_seconds', extract(epoch FROM finished_at - started_at), 's', '{"synthetic": true}' FROM pipeline_runs WHERE flow_name = 'import_csv'""")
    cursor.execute("""INSERT INTO data_quality_results (run_id, check_name, layer, dataset, severity, status, rows_checked, rows_failed, threshold)
        SELECT run_id, 'validity', 'silver', 'job_listing_snapshots', 'warn', CASE WHEN records_rejected = 0 THEN 'passed' ELSE 'failed' END, records_fetched, records_rejected, 0 FROM ingestion_batches WHERE status = 'loaded'""")
    cursor.execute("INSERT INTO ai_invocations (occurred_at, purpose, tool, notes) VALUES (now(), %s, 'synthetic', %s)", (f"{LABEL} row: no such use took place", ODD))
