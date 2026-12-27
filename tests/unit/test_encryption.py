"""Encryption as backups use it: streams, two keys, damage, and errors that say what happened without showing a key."""
from __future__ import annotations

import io
import os

import pytest

from automation_engine.core import encryption
from automation_engine.core.errors import EngineError

CONTENT = os.urandom(200_000)


@pytest.fixture(scope="module")
def keys():
    return [encryption.parse_private_key(encryption.new_key_file()[1]) for _ in range(3)]


@pytest.fixture(scope="module")
def encrypted(keys) -> bytes:
    target = io.BytesIO()
    encryption.encrypt(io.BytesIO(CONTENT), target, [encryption.public_key(key) for key in keys[:2]])
    return target.getvalue()


def open_with(data: bytes, key) -> bytes:
    target = io.BytesIO()
    encryption.decrypt(io.BytesIO(data), target, key)
    return target.getvalue()


def test_either_key_opens_the_file_and_another_does_not(encrypted, keys):
    assert open_with(encrypted, keys[0]) == open_with(encrypted, keys[1]) == CONTENT
    with pytest.raises(encryption.DecryptionError):
        open_with(encrypted, keys[2])


@pytest.mark.parametrize("damage", [
    lambda d: b"", lambda d: d[:50], lambda d: d[:-1], lambda d: d[:len(d) // 2], lambda d: d + b"x",
    *[lambda d, at=at: d[:int(len(d) * at)] + bytes([d[int(len(d) * at)] ^ 1]) + d[int(len(d) * at) + 1:] for at in (0, 0.001, 0.3, 0.999)],
])
def test_every_damage_is_noticed(encrypted, keys, damage):
    with pytest.raises(encryption.DecryptionError):
        open_with(damage(encrypted), keys[0])


def test_digests_describe_content_and_result(keys):
    target = io.BytesIO()
    content, stored = encryption.encrypt(io.BytesIO(CONTENT), target, [encryption.public_key(keys[0])])
    read, written = encryption.decrypt(io.BytesIO(target.getvalue()), io.BytesIO(), keys[0])
    assert (read, written) == (stored, content)
    assert content.size == len(CONTENT) and stored.size == len(target.getvalue())


class Failing:
    def __init__(self, error: Exception, after: int) -> None:
        self.error, self.left = error, after

    def _step(self) -> None:
        if self.left <= 0:
            raise self.error
        self.left -= 1

    def write(self, data) -> int:
        self._step()
        return len(data)

    def read(self, size=-1) -> bytes:
        self._step()
        return b"x" * 1000

    def flush(self) -> None:
        pass


@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), EngineError("pg_dump failed")])
@pytest.mark.parametrize("size", [0, 100, 70_000])
def test_no_error_of_a_stream_is_lost_at_any_position(keys, error, size):
    """pyrage 1.4.0 reports success when the last write fails; a backup would look complete and could never be opened."""
    public, content = [encryption.public_key(keys[0])], CONTENT[:size]
    encrypted = io.BytesIO()
    encryption.encrypt(io.BytesIO(content), encrypted, public)
    for action, data, key in ((encryption.encrypt, content, public), (encryption.decrypt, encrypted.getvalue(), keys[0])):
        counter = Failing(error, 10**9)
        action(io.BytesIO(data), counter, key)
        writes = 10**9 - counter.left
        assert writes or action is encryption.decrypt and size == 0
        for position in range(writes):
            with pytest.raises(type(error)) as raised:
                action(io.BytesIO(data), Failing(error, position), key)
            assert raised.value is error
    for position in range(3):
        with pytest.raises(type(error)):
            encryption.encrypt(Failing(error, position), io.BytesIO(), public)


def test_key_file_is_read_back_and_typing_errors_are_noticed_without_showing_the_key():
    public, text = encryption.new_key_file()
    private = text.splitlines()[-1]
    assert encryption.public_key(encryption.parse_private_key(text)) == encryption.public_key(encryption.parse_private_key(f" {private} ")) == public
    assert encryption.PRIVATE_KEY.search(text.encode())
    wrong = private[:-1] + ("Q" if private[-1] != "Q" else "P")
    for bad in (wrong, private[:-5], "", public, f"{private}\n{private}", private.replace("KEY-1", "KEY-PQ-1")):
        with pytest.raises(EngineError) as error:
            encryption.parse_private_key(bad)
        assert private[20:40] not in str(error.value) and error.value.__cause__ is None
    with pytest.raises(EngineError, match="not a public key"):
        encryption.parse_public_key(private)
