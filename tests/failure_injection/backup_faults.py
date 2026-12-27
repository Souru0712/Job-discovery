"""Interrupt a backup command at a chosen step, with the method of faults.py, plus the programs that a backup starts.

Run as a program, this is the process that gets killed: python -m tests.failure_injection.backup_faults <mode> <step> <job as JSON>
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from unittest.mock import patch

from pydantic import SecretStr

from automation_engine.core import encryption
from automation_engine.core.settings import Settings, get_settings
from automation_engine.storage import backup_folder
from automation_engine.storage.backup_folder import BackupFolder
from automation_engine.workflows.backup.copy import copy
from automation_engine.workflows.backup.create import create
from automation_engine.workflows.backup.restore import Durations, compare, restore
from automation_engine.workflows.backup.verify import verify
from tests.failure_injection.faults import Faults


class BackupFaults(Faults):
    """Also counts started programs, every write into a stream, replaced files and removed folders."""

    def kill_program(self, action, conn, path):
        """The started program dies at once, for example because Docker is stopped."""
        process = action()
        process.kill()
        return process

    def __enter__(self) -> BackupFaults:
        super().__enter__()
        faults, start, replace, remove = self, subprocess.Popen, Path.replace, shutil.rmtree

        def popen(arguments, *args, **kwargs):
            name = next((a for a in arguments if a.startswith("pg_")), arguments[0])
            return faults.step(f"program: {name}", lambda: start(arguments, *args, **kwargs))

        self._patches += [added := patch.object(subprocess, "Popen", popen)]
        added.start()
        guarded = encryption._Counted._keep_error

        def keep_error(stream, action, *args):
            if action.__name__ != "write":
                return guarded(stream, action, *args)
            return guarded(stream, lambda data: faults.step("stream: write", lambda: action(data), durable=True), *args)

        self._patches += [added := patch.object(encryption._Counted, "_keep_error", keep_error)]
        added.start()
        # One step with all its attempts. How many it needs depends on what else Windows does with the files.
        rename_folder = backup_folder._rename_folder
        self._patches += [added := patch.object(backup_folder, "_rename_folder", lambda source, target: faults.step("file: rename", lambda: rename_folder(source, target), path=source, durable=True))]
        added.start()
        for owner, name, original in ((Path, "replace", replace), (shutil, "rmtree", remove)):
            def of_path(path, *args, _name=name, _original=original, **kwargs):
                return faults.step(f"file: {_name}", lambda: _original(path, *args, **kwargs), path=Path(path), durable=True)
            self._patches += [added := patch.object(owner, name, of_path)]
            added.start()
        return self


@dataclass(frozen=True)
class Job:
    """One backup command and everything it works on."""

    flow: str
    settings: dict[str, str]  # differences to the settings of the project; never contains a password
    folder: str
    source: str = ""
    target: str = ""
    backup_id: str = ""
    environment: dict[str, str] = field(default_factory=dict, repr=False)  # passwords of the drill and a test key

    def resolved(self) -> Settings:
        paths = {name: Path(value) if name.endswith("_dir") else value for name, value in self.settings.items()}
        return get_settings().model_copy(update=paths | {name: SecretStr(value) for name, value in self.environment.items() if name.startswith("db_")})

    def run(self, faults: Faults | None = None) -> list[str]:
        """Do what the command does, and return the problems it reports."""
        settings, folder = self.resolved(), BackupFolder(Path(self.folder))
        target = BackupFolder(Path(self.target)) if self.target else None
        key = encryption.parse_private_key(self.environment["key"]) if "key" in self.environment else None
        with faults or BackupFaults("nothing"):
            if self.flow == "create":
                return list(create(settings, folder, Path(self.source)).problems)
            if self.flow == "copy":
                return copy(folder, target, self.backup_id)
            if self.flow == "verify":
                with folder.lock():
                    return verify(folder, self.backup_id, key)
            return compare(settings, restore(settings, folder, self.backup_id, key, Durations()))

    def as_json(self) -> str:
        return json.dumps(asdict(self) | {"environment": {}})


if __name__ == "__main__":
    mode, at, text = sys.argv[1:]
    job = Job(**json.loads(text) | {"environment": json.loads(os.environ.get("ENGINE_TEST_JOB", "{}"))})
    print("ready", flush=True)
    job.run(BackupFaults(mode, int(at), settings=job.resolved()))
