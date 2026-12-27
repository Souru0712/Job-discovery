"""The search for secrets must not depend on where a secret happens to be in a stream."""
from __future__ import annotations

import io

from automation_engine.core import encryption
from automation_engine.storage import repository

PASSWORD = "a-password-of-sample-data"


def test_secret_is_found_at_every_position_around_the_border_of_two_blocks():
    key = encryption.new_key_file()[1].splitlines()[-1]
    for secret in (PASSWORD, key):
        for start in range(repository._BLOCK - len(secret) - 1, repository._BLOCK + 2):
            content = b"x" * start + b" " + secret.encode() + b" " + b"x" * 100
            assert repository._has_secret(io.BytesIO(content), [PASSWORD]), start


def test_content_without_a_secret_is_accepted():
    public = encryption.new_key_file()[0]
    content = b"x" * (repository._BLOCK - 5) + PASSWORD[:-1].encode() + b" AGE-SECRET-KEY-1... " + public.encode()
    assert not repository._has_secret(io.BytesIO(content), [PASSWORD])
