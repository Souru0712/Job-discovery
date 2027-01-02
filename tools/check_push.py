"""Stop a push that would publish something private. Started by .githooks/pre-push: python -m tools.check_push <address>

Git writes one line per branch or tag to stdin: local name, local commit, remote name, remote commit. Whatever cannot be
checked stops the push.
"""
from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

import httpx

from automation_engine.core.encryption import PRIVATE_KEY
from automation_engine.core.errors import EngineError, describe_error
from automation_engine.core.settings import PROJECT_ROOT, get_settings
from tools import backup_test

GITHUB = re.compile(r"(?:https://(?:[^@/]+@)?|(?:ssh://)?git@)github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?")
PUBLIC_ON_PURPOSE = {"souru0712/job-discovery"}  # decided by the user (E-028); nothing is added here without such a decision
OTHER_KEYS = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bgh[pousr]_[A-Za-z0-9]{36}|\bgithub_pat_\w{50}|\bAKIA[0-9A-Z]{16}\b|\bsk-ant-[\w-]{20}")


def refuse_public(address: str) -> None:
    """Accept only a repository that is public on purpose, or that GitHub does not show to a visitor who is not signed in."""
    if not (match := GITHUB.fullmatch(address)):  # the address can contain a password, so it is never repeated
        raise EngineError("This is not an address of GitHub, so it is not known whether others can read it")
    name = "/".join(match.groups())
    if name.lower() in PUBLIC_ON_PURPOSE:
        return
    try:
        status = httpx.get(f"https://api.github.com/repos/{name}", timeout=15, follow_redirects=True).status_code
    except httpx.HTTPError as error:
        raise EngineError(f"GitHub could not be asked whether {name} is public: {type(error).__name__}") from None
    if status == 200:
        raise EngineError(f"{name} is public. Make it private first: on GitHub under Settings > Danger Zone")
    if status != 404:
        raise EngineError(f"GitHub answered {status}, so it is not known whether {name} is public. Try again later")


def find_private(repository: Path, commits: Sequence[str], passwords: Iterable[str]) -> list[str]:
    """Search everything that these commits contain, also what was deleted later. Name the places and never the content."""

    def git(*arguments: str, stdin: bytes = b"", accepted: tuple[int, ...] = (0,)) -> bytes:
        result = subprocess.run(["git", "-C", str(repository), *arguments], input=stdin, capture_output=True)
        if result.returncode not in accepted:
            raise EngineError(f"git {arguments[0]} failed, so the commits could not be searched")
        return result.stdout

    wanted, found = [password.encode() for password in passwords], []
    contents, position = git("cat-file", "--batch=%(objecttype) %(objectsize) %(rest)", stdin=git("rev-list", "--objects", *commits)), 0
    while position < len(contents):
        start = contents.index(b"\n", position) + 1
        kind, size, path = contents[position : start - 1].split(b" ", 2)
        content, position = contents[start : start + int(size)], start + int(size) + 1
        if PRIVATE_KEY.search(content) or OTHER_KEYS.search(content) or any(password in content for password in wanted):
            found.append(f"{(path or kind).decode()} contains a password, a private key or an access token")
    paths = git("log", "-m", "--name-only", "--format=", "-z", *commits)
    ignored = git("check-ignore", "--no-index", "-z", "--stdin", stdin=paths, accepted=(0, 1))  # 1: none of them
    return sorted({*found, *(f"{path.decode()} is a file that .gitignore keeps out of Git" for path in ignored.split(b"\0") if path)})


def known_passwords() -> list[str]:
    """Return the passwords of the real system, and of the synthetic one if it exists."""
    synthetic = backup_test.synthetic_settings().secret_values() if backup_test.PASSWORDS.exists() else []
    return get_settings().secret_values() + synthetic


def main(address: str, lines: Iterable[str]) -> int:
    commits = [commit for commit in (line.split()[1] for line in lines if line.strip()) if commit.strip("0")]
    if not commits:  # only deletes branches or tags on the server
        return 0
    try:
        refuse_public(address)
        if found := find_private(PROJECT_ROOT, commits, known_passwords()):
            raise EngineError(f"The commits contain something private. Deleting it in a new commit is not enough:\n  {'\n  '.join(found)}")
    except EngineError as error:
        print(f"Push stopped. {describe_error(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.stdin))
