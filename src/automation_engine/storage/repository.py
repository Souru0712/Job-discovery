"""The Git repository as part of a backup: its history, and proof that no secret is in it."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from automation_engine.core.encryption import PRIVATE_KEY
from automation_engine.core.errors import EngineError
from automation_engine.storage.database_copy import program

_HISTORY = ("--branches", "--tags", "HEAD")
_BLOCK = 1024 * 1024
_OVERLAP = 4096  # longer than any password or key, so that none is missed at the end of a block


class SecretFoundError(EngineError):
    """A backup would contain a password or a private key."""


def commit(repository: Path) -> tuple[str, bool]:
    """Return the current commit, and whether files were changed since."""
    changed = _git(repository, "status", "--porcelain")
    return _git(repository, "rev-parse", "HEAD").strip(), bool(changed)


def contains(repository: Path, commit_id: str) -> bool:
    """Tell whether the repository knows a commit."""
    try:
        _git(repository, "cat-file", "-e", f"{commit_id}^{{commit}}")
    except EngineError:
        return False
    return True


@contextmanager
def bundle(repository: Path) -> Iterator[BinaryIO]:
    """Stream all branches and tags with their history, in a format that `git clone` reads."""
    with program(["git", "-C", str(repository), "bundle", "create", "--quiet", "-", *_HISTORY], "git") as stream:
        yield stream


def refuse_secrets(repository: Path, files: Sequence[Path], secrets: Sequence[str]) -> None:
    """Search what will be backed up for passwords and private keys, including everything ever committed."""
    for path in files:
        with path.open("rb") as file:
            if _has_secret(file, secrets):
                raise SecretFoundError(f"{path.name} contains a password or a private key. Remove it first")
    # The passwords are compared here and not given to git, because other programs can see its arguments.
    objects = ["git", "-C", str(repository), "rev-list", "--objects", *_HISTORY]
    contents = ["git", "-C", str(repository), "cat-file", "--batch=%(objecttype) %(rest)"]
    with (
        subprocess.Popen(objects, stdout=subprocess.PIPE) as names,  # noqa: S603 - fixed arguments
        subprocess.Popen(contents, stdin=names.stdout, stdout=subprocess.PIPE) as history,  # noqa: S603
    ):
        assert names.stdout is not None and history.stdout is not None  # noqa: S101 - narrows the types
        names.stdout.close()  # only the second program reads it, and must notice its end
        found = _has_secret(history.stdout, secrets)  # type: ignore[arg-type]
    if found:
        raise SecretFoundError("The Git history contains a password or a private key. Change that password or key")
    if names.returncode or history.returncode:
        raise EngineError("The Git history could not be searched for secrets")


def _has_secret(stream: BinaryIO, secrets: Sequence[str]) -> bool:
    wanted = [secret.encode() for secret in secrets]
    previous = b""
    while block := stream.read(_BLOCK):
        window = previous + block
        if PRIVATE_KEY.search(window) or any(secret in window for secret in wanted):
            return True
        previous = window[-_OVERLAP:]
    return False


def _git(repository: Path, *arguments: str) -> str:
    try:
        result = subprocess.run(  # noqa: S603 - a list of arguments, without a shell
            ["git", "--no-optional-locks", "-C", str(repository), *arguments],  # noqa: S607 - git has no fixed location
            capture_output=True, text=True, encoding="utf-8", check=True,
        )  # fmt: skip
    except (OSError, subprocess.CalledProcessError):
        raise EngineError(f"git {arguments[0]} failed in {repository}. Is it a Git repository?") from None
    return result.stdout
