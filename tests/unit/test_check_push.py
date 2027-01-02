"""A push must stop when the repository is public by accident, when that is unknown, and when something private is anywhere in the commits."""
from __future__ import annotations

import subprocess
from types import SimpleNamespace

import httpx
import pytest

from automation_engine.core import encryption
from automation_engine.core.settings import PROJECT_ROOT
from tools import check_push

ADDRESS = "https://github.com/somebody/something.git"
PASSWORD = "a-password-of-sample-data"
KEYS = {  # assembled, so that the check does not find this file
    "password": PASSWORD,
    "age key": encryption.new_key_file()[1],
    "SSH key": "-----BEGIN OPENSSH " + "PRIVATE KEY-----",
    "token": "ghp_" + "a1" * 18,
}


@pytest.fixture
def github(monkeypatch):
    """Answer like GitHub, and keep the addresses that were asked for."""
    asked = []

    def answer(status):
        def get(url, **_):
            asked.append(url)
            if isinstance(status, Exception):
                raise status
            return SimpleNamespace(status_code=status)

        monkeypatch.setattr(check_push.httpx, "get", get)
        return asked

    return answer


@pytest.fixture
def repo(tmp_path):
    """An empty repository with a function that writes or deletes files and commits the result."""
    def git(*arguments):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com", *arguments], check=True, capture_output=True, text=True).stdout.strip()

    def commit(files, message="change"):
        for name, text in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.unlink() if text is None else path.write_text(text, encoding="utf-8")
            git("add", "--force", "--all", name)
        git("commit", "--quiet", "--message", message)
        return git("rev-parse", "HEAD")

    git("init", "--quiet")
    commit({".gitignore": ".env\n/local/\n", "readme.md": "hello"})
    return SimpleNamespace(path=tmp_path, commit=commit)


@pytest.mark.parametrize("address", [ADDRESS, "https://github.com/somebody/something", "https://user:word@github.com/somebody/something.git", "git@github.com:somebody/something.git", "ssh://git@github.com/somebody/something.git"])
def test_private_repository_is_accepted_and_asked_for_without_a_password(github, address):
    asked = github(404)
    check_push.refuse_public(address)
    assert asked == ["https://api.github.com/repos/somebody/something"]


@pytest.mark.parametrize(("status", "message"), [(200, "Make it private first"), (403, "not known"), (500, "not known"), (httpx.ConnectError("x"), "could not be asked")])
def test_public_or_unknown_repository_is_refused(github, capsys, status, message):
    github(status)
    assert check_push.main(ADDRESS, ["refs/heads/main 1234 refs/heads/main 0000"]) == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("address", ["https://user:word@gitlab.com/a/b.git", "https://github.com.example.com/a/b", "C:/somewhere", ""])
def test_unknown_server_is_refused_without_repeating_the_address(github, capsys, address):
    asked = github(404)
    assert check_push.main(address, ["refs/heads/main 1234 refs/heads/main 0000"]) == 1
    assert not asked and "word" not in capsys.readouterr().err


@pytest.mark.parametrize("address", ["https://github.com/Souru0712/Job-discovery.git", "git@github.com:souru0712/job-discovery"])
def test_repository_that_is_public_on_purpose_is_accepted_but_its_commits_are_searched(github, monkeypatch, capsys, address):
    github(200)
    searched = []
    monkeypatch.setattr(check_push, "known_passwords", list)
    monkeypatch.setattr(check_push, "find_private", lambda _, commits, __: searched.append(commits) or ["a.md contains a password"])
    assert check_push.main(address, ["refs/heads/main 1234 refs/heads/main 0000"]) == 1
    assert searched == [["1234"]] and "a.md contains a password" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["Souru0712/Job-discovery-2", "Souru0712/other", "somebody/Job-discovery"])
def test_other_public_repositories_are_still_refused(github, name):
    github(200)
    with pytest.raises(check_push.EngineError, match="Make it private first"):
        check_push.refuse_public(f"https://github.com/{name}.git")


def test_deleting_a_branch_on_the_server_needs_no_check(github):
    github(200)
    assert check_push.main(ADDRESS, [f"(delete) {'0' * 40} refs/heads/old 1234"]) == 0


@pytest.mark.parametrize("kind", KEYS)
def test_secret_is_found_even_if_it_was_deleted_later(repo, kind):
    repo.commit({"notes/a b.md": f"text {KEYS[kind]} text"})
    head = repo.commit({"notes/a b.md": None})
    assert check_push.find_private(repo.path, [head], [PASSWORD]) == ["notes/a b.md contains a password, a private key or an access token"]


def test_secret_in_a_commit_message_is_found(repo):
    head = repo.commit({"a.md": "x"}, message=f"uses {PASSWORD}")
    assert check_push.find_private(repo.path, [head], [PASSWORD]) == ["commit contains a password, a private key or an access token"]


def test_ignored_file_is_found_even_if_it_was_deleted_later(repo):
    repo.commit({"local/result.md": "value", ".env": "A=1"})
    repo.commit({"local/result.md": None, ".env": None})
    head = repo.commit({"a.md": "x"})
    assert check_push.find_private(repo.path, [head], []) == [f"{name} is a file that .gitignore keeps out of Git" for name in (".env", "local/result.md")]


def test_commits_without_anything_private_are_accepted(repo):
    head = repo.commit({"src/x.py": "AGE-SECRET-KEY-1... age1abc -----BEGIN PUBLIC KEY-----", "empty.txt": "", "docs/local/ok.md": "x"})
    assert check_push.find_private(repo.path, [head], [PASSWORD]) == []


def test_only_commits_that_are_pushed_are_searched(repo):
    clean = repo.commit({"a.md": "x"})
    repo.commit({"a.md": PASSWORD})
    assert check_push.find_private(repo.path, [clean], [PASSWORD]) == []


def test_git_starts_the_check_and_nothing_arrives(tmp_path):
    """The real hook with the real commits. A folder is not an address of GitHub, so the push must stop."""
    subprocess.run(["git", "init", "--quiet", "--bare", str(tmp_path)], check=True)
    push = subprocess.run(["git", "-C", str(PROJECT_ROOT), "-c", "core.hooksPath=.githooks", "push", str(tmp_path), "HEAD:refs/heads/main"], capture_output=True, text=True, encoding="utf-8")
    assert push.returncode and "Push stopped" in push.stderr
    assert not subprocess.run(["git", "-C", str(tmp_path), "for-each-ref"], capture_output=True, text=True).stdout
