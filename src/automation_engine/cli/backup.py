"""engine backup: create, check and copy encrypted backups. Restoring is done by tools/restore_drill.py."""

from __future__ import annotations

import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

import typer
from pyrage.x25519 import Identity

from automation_engine.cli.common import command
from automation_engine.core import encryption
from automation_engine.core.errors import ConfigurationError, EngineError
from automation_engine.core.settings import PROJECT_ROOT, Settings
from automation_engine.storage.backup_folder import BackupFolder, Kind
from automation_engine.workflows.backup import manifest
from automation_engine.workflows.backup.copy import copy as copy_backup
from automation_engine.workflows.backup.create import create as create_backup
from automation_engine.workflows.backup.verify import verify as verify_backup

app = typer.Typer(no_args_is_help=True, help="Encrypted backups")
keys_app = typer.Typer(no_args_is_help=True, help="Keys for backups")
app.add_typer(keys_app, name="keys")

FolderOption = Annotated[Path | None, typer.Option("--folder", help="Default: ENGINE_BACKUP_DIR")]
IdOption = Annotated[str | None, typer.Option("--id", help="Default: the newest backup")]
KeyOption = Annotated[Path | None, typer.Option("--key-file", help="File with a private key, or - to type it")]


def _open(settings: Settings, folder: Path | None = None) -> BackupFolder:
    if (root := folder or settings.backup_dir) is None:
        raise ConfigurationError("ENGINE_BACKUP_DIR is not set. Prepare a folder with `engine backup init`")
    return BackupFolder(root)


def read_key(path: Path) -> Identity:
    """Read a private key from a file, or without showing it from the keyboard."""
    if str(path) == "-":
        return encryption.parse_private_key(typer.prompt("Private key", hide_input=True))
    try:
        return encryption.parse_private_key(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        raise EngineError(f"The key file {path} cannot be read") from None


def _existing(path: Path) -> Path:
    """Return the path itself or its nearest parent that exists."""
    return next(p for p in (path.resolve(), *path.resolve().parents) if p.exists())


@app.command("init")
def init(
    folder: Path,
    public_key: Annotated[list[str], typer.Option(help="Give two, so that one lost key does no harm")],
    kind: Annotated[str, typer.Option(help="local, or external for a disk that is not always connected")] = "local",
) -> None:
    """Prepare an empty folder for encrypted backups."""
    with command("backup init") as settings:
        if kind not in ("local", "external"):
            raise EngineError("--kind is local or external")
        checked: Kind = "external" if kind == "external" else "local"
        if checked == "external" and _existing(folder).stat().st_dev == _existing(settings.data_dir).stat().st_dev:
            raise EngineError(f"{folder} is on the same drive as the data, so it is not external")
        prepared = BackupFolder.initialize(folder, checked, public_key)
        typer.echo(f"{folder}: prepared as {prepared.kind} folder for {len(prepared.public_keys)} key(s)")
        if len(prepared.public_keys) == 1:
            typer.secho("Only one key: if it is lost, no backup in this folder can ever be opened", fg="yellow")


@app.command("create")
def create() -> None:
    """Back up PostgreSQL, Bronze, Git history and private configuration, then read everything again."""
    with command("backup create") as settings:
        result = create_backup(settings, _open(settings))
        typer.echo(
            f"{result.backup_id}: {result.rows} rows, {result.bronze_files} Bronze file(s), "
            f"{result.new_bronze_files} of them new"
        )
        if result.has_uncommitted_changes:
            typer.secho("Changes that are not committed to Git are not in the backup", fg="yellow")
        for gap in result.gaps:
            typer.secho(f"  not in the backup, because it is {gap.reason}: {gap.path}", fg="red")
        if result.problems or result.gaps:
            raise typer.Exit(1)
        typer.echo("Created and verified. Not proven yet: that it can be restored")


@app.command("verify")
def verify(folder: FolderOption = None, backup_id: IdOption = None, key_file: KeyOption = None) -> None:
    """Read a backup again and compare hashes. With a key, also decrypt everything and check the content."""
    with command("backup verify") as settings:
        opened = _open(settings, folder)
        key = read_key(key_file) if key_file else None
        with opened.lock():
            chosen = backup_id or opened.newest()
            problems = verify_backup(opened, chosen, key)
        typer.echo(f"{chosen}: {len(problems)} problem(s){'' if key else ', checked without a key'}")
        for problem in problems:
            typer.secho(f"  {problem}", fg="red")
        if problems:
            raise typer.Exit(1)


@app.command("copy")
def copy(target: Path, folder: FolderOption = None, backup_id: IdOption = None) -> None:
    """Copy a backup to another prepared folder and check it there."""
    with command("backup copy") as settings:
        source, destination = _open(settings, folder), BackupFolder(target)
        chosen = backup_id or source.newest()
        if copy_backup(source, destination, chosen):
            raise typer.Exit(1)
        typer.echo(f"{chosen}: copied to the {destination.kind} folder and verified there")


@app.command("list")
def list_backups(folder: FolderOption = None) -> None:
    """Show every backup with its four states. None of them implies another."""
    with command("backup list") as settings:
        opened = _open(settings, folder)
        now = datetime.now(UTC)
        for backup_id in opened.backups():
            states = {"created": True, "verified": False, "copied externally": False, "restored": False}
            for event in opened.events(backup_id):  # the newest result counts
                if event.check == "copied":
                    if event.details["kind"] == "external":
                        states["copied externally"] = event.passed
                else:
                    states[event.check] = event.passed
            age = (now - opened.taken_at(backup_id)).total_seconds() / 3600
            shown = "  ".join(f"[{'x' if done else ' '}] {state}" for state, done in states.items())
            typer.echo(f"{backup_id}  {age:6.1f} h old  {shown}")
        for path in (opened.root / "backups").glob("*.partial"):
            typer.secho(f"{path.name}: not a backup, was interrupted. The next command removes it", fg="yellow")
        typer.echo(f"{shutil.disk_usage(opened.root).free / 1e9:.1f} GB free")


@keys_app.command("create")
def create_key(out: Annotated[Path, typer.Option(help="New file, best on a removable stick")]) -> None:
    """Create a key pair. The public key is shown; the private key is only in the file."""
    with command("backup keys create"):
        target = out.resolve()
        if target.is_relative_to(PROJECT_ROOT) or any((p / "backup-folder.json").exists() for p in target.parents):
            raise EngineError("A private key must not be kept in the project or next to the backups it opens")
        public, text = encryption.new_key_file()
        try:
            with target.open("x", encoding="utf-8", newline="\n") as file:
                file.write(text)
        except FileExistsError:
            raise EngineError(f"{out} exists already; keys are never overwritten") from None
        typer.echo(f"Public key, for `engine backup init`:\n{public}")
        typer.secho(f"Private key: in {out}. Whoever has it can read the backups", fg="yellow")


@keys_app.command("check")
def check_key(key_file: KeyOption = None, folder: FolderOption = None) -> None:
    """Tell whether a private key opens the newest backup of a folder."""
    with command("backup keys check") as settings:
        opened = _open(settings, folder)
        key = read_key(key_file or Path("-"))
        if encryption.public_key(key) not in opened.public_keys:
            raise EngineError("This key does not belong to this folder")
        chosen = opened.newest()
        manifest.read(opened, chosen, key)
        typer.echo(f"This key opens {chosen}")
