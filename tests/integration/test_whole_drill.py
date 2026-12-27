"""Complete restore drills as a person runs them, with this project's own code in the backup. The "main" system is synthetic."""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from automation_engine.core.settings import PROJECT_ROOT, get_settings
from automation_engine.storage.backup_folder import BackupFolder
from automation_engine.workflows.backup.create import create
from tests.backup_sample import file_contents, import_csv, make_repository, make_system, new_folder
from tools import restore_drill
from tools.restore_drill import DRILL_PROJECT, docker, drill_resources, main_system, other_resources, run_drill
from tools.schema_db import temporary_database

# Ends the process while the drill environment is running, without any clean-up.
KILLED_DRILL = """
import os, sys
from pathlib import Path
from automation_engine.cli.backup import read_key
from automation_engine.core.settings import get_settings
from automation_engine.storage.backup_folder import BackupFolder
from tools import restore_drill
restore_drill.restore = lambda settings, *rest: ((settings.data_dir).mkdir(), (settings.data_dir / "plain.txt").write_text("not encrypted"), os._exit(77))
restore_drill.run_drill(get_settings(), BackupFolder(Path(sys.argv[1])), sys.argv[2], read_key(Path(sys.argv[3])))
"""


@pytest.fixture(scope="module")
def whole(tmp_path_factory):
    base = tmp_path_factory.mktemp("whole")
    with temporary_database() as name:
        settings = make_system(name, base / "system")
        folder, keys = new_folder(base / "backups")
        yield settings, folder, keys, create(settings, folder).backup_id


def folders() -> list[Path]:
    return [p for p in Path(tempfile.gettempdir()).glob(f"{DRILL_PROJECT}-*") if p.is_dir()]


def test_drill_after_a_killed_one_restores_and_removes_only_its_own_things(whole, tmp_path):
    settings, folder, keys, backup_id = whole
    (tmp_path / "key").write_text(str(keys[1]))
    killed = subprocess.run([sys.executable, "-c", KILLED_DRILL, str(folder.root), backup_id, str(tmp_path / "key")], cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=90)
    assert killed.returncode == 77, killed.stderr[-500:]
    assert len(drill_resources()) == 3 and len(folders()) == 1, "container, volume, network and folder of the killed drill"

    foreign = f"{DRILL_PROJECT}-not-mine"  # things of somebody else with a similar name
    try:
        for kind in ("volume", "network"):
            docker(kind, "create", "--label", "engine-test=foreign", foreign)
        before, main, others = file_contents(folder.root), main_system(settings), other_resources()
        result = run_drill(settings, folder, backup_id, keys[0])
        assert result.problems == []
        assert main_system(settings) == main and other_resources() == others
        assert [docker(kind, "inspect", "--format", "{{.Name}}", foreign).strip() for kind in ("volume", "network")] == [foreign] * 2
    finally:
        for kind in ("volume", "network"):
            docker(kind, "rm", foreign)
    assert drill_resources() == [] and folders() == []
    assert any("interrupted drill" in note for note in result.notes)
    assert any("2 batch(es) checked, 0 problem(s)" in note for note in result.notes), result.notes
    after = file_contents(folder.root)
    assert {name: after[name] for name in before} == before and len(after) == len(before) + 1
    event = folder.events(backup_id)[-1]
    assert (event.check, event.passed, event.details["problems"], event.details["full"]) == ("restored", True, 0, False)
    assert event.details["recovery_seconds"] >= sum(event.details["seconds"].values()) - event.details["seconds"]["clean up"] - 1


def test_failed_drill_is_recorded_cleaned_up_and_does_not_start_unknown_code(whole, tmp_path, monkeypatch, capsys):
    settings, _, _, _ = whole
    folder, keys = new_folder(tmp_path / "backups")
    backup_id = create(settings, folder, make_repository(tmp_path / "repository")).backup_id
    original = restore_drill.compare

    def compare_changed(target, manifest):
        import_csv(settings, "title,company,url\nNew,Sample Co,https://example.com/new\n", tmp_path)  # somebody works in the main system meanwhile
        return [*original(target, manifest), "table x differs"]

    monkeypatch.setattr(restore_drill, "compare", compare_changed)
    monkeypatch.setattr(restore_drill, "get_settings", lambda: settings)
    (tmp_path / "key").write_text(str(keys[0]))
    monkeypatch.setattr(sys, "argv", ["restore_drill", str(folder.root), "--key-file", str(tmp_path / "key")])
    assert restore_drill.main() == 1
    output = capsys.readouterr().out
    assert "PROBLEM: table x differs" in output and "The main system changed during the drill (the tables, the Bronze files)" in output
    assert [e.passed for e in folder.events(backup_id) if e.check == "restored"] == [False]
    assert drill_resources() == [] and folders() == []

    monkeypatch.setattr(restore_drill, "compare", original)
    monkeypatch.setattr(restore_drill, "get_settings", lambda: settings.model_copy(update={"db_port": 1}))  # the main server is gone, as after a real loss
    assert restore_drill.main() == 0
    output = capsys.readouterr().out
    assert "does not know its commit" in output and "could not be reached" in output and "equals the original" in output
    assert [e.passed for e in folder.events(backup_id) if e.check == "restored"] == [False, True]


def test_drill_does_not_start_without_a_usable_backup(tmp_path, monkeypatch, capsys):
    folder, keys = new_folder(tmp_path / "backups")
    (tmp_path / "key").write_text(str(keys[0]))
    monkeypatch.setattr(restore_drill, "get_settings", lambda: get_settings().model_copy(update={"backup_dir": None}))
    for arguments, message in (([], "Name a backup folder"), ([str(tmp_path)], "not a backup folder"), ([str(folder.root), "--key-file", str(tmp_path / "key")], "contains no backup")):
        monkeypatch.setattr(sys, "argv", ["restore_drill", *arguments])
        assert restore_drill.main() == 1
        assert message in capsys.readouterr().err
    assert isinstance(folder, BackupFolder) and drill_resources() == []
