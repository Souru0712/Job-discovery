"""Encrypted files in the age format (https://age-encryption.org).

Encrypting needs only public keys, so a backup needs no secret. Everything is streamed: plain content passes through
memory in small pieces and is never written to a file by this module.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, BinaryIO

import pyrage
from pyrage.x25519 import Identity, Recipient

from automation_engine.core.errors import EngineError

# Assembled, so that a search for private keys does not find this line.
PRIVATE_KEY = re.compile(rb"AGE-SECRET-KEY-" + rb"(?:PQ-)?1[02-9AC-HJ-NP-Z]{50,}")


class DecryptionError(EngineError):
    """The key does not open the file, or the file is damaged."""


@dataclass(frozen=True)
class Digest:
    """Size and SHA-256 of a stream."""

    size: int
    sha256: str


class _Counted:
    """Hash and count what passes through, and keep an error that pyrage would reduce to text."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream, self._hash, self._size = stream, hashlib.sha256(), 0
        self.error: BaseException | None = None

    def read(self, size: int = -1) -> bytes:
        data: bytes = self._keep_error(self._stream.read, size)
        self._add(data)
        return data

    def write(self, data: bytes) -> int:
        self._keep_error(self._stream.write, data)
        self._add(data)
        return len(data)

    def flush(self) -> None:
        self._keep_error(self._stream.flush)

    def _add(self, data: bytes) -> None:
        self._hash.update(data)
        self._size += len(data)

    def _keep_error(self, action: Callable[..., Any], *args: object) -> Any:
        try:
            return action(*args)
        except BaseException as error:
            self.error = error
            raise

    @property
    def digest(self) -> Digest:
        return Digest(self._size, self._hash.hexdigest())


def encrypt(source: BinaryIO, target: BinaryIO, public_keys: Sequence[str]) -> tuple[Digest, Digest]:
    """Encrypt a stream so that any of the keys can open it. Return the digests of the content and of the result."""
    return _stream(pyrage.encrypt_io, source, target, [parse_public_key(key) for key in public_keys])


def decrypt(source: BinaryIO, target: BinaryIO, key: Identity) -> tuple[Digest, Digest]:
    """Decrypt a stream. Return the digests of the encrypted file and of its content.

    The target may have received a part of the content when this fails.
    """
    return _stream(pyrage.decrypt_io, source, target, [key])


def _stream(
    action: Callable[..., None], source: BinaryIO, target: BinaryIO, keys: Sequence[object]
) -> tuple[Digest, Digest]:
    reader, writer = _Counted(source), _Counted(target)
    failure: Exception | None = None
    try:
        action(reader, writer, keys)
    except (pyrage.EncryptError, pyrage.DecryptError, OSError) as error:
        failure = error
    # Also without an exception: pyrage 1.4.0 says nothing when the last write fails, as on a full disk (E-017).
    if original := reader.error or writer.error:
        raise original
    if failure:
        raise DecryptionError(f"The key does not open this file, or the file is damaged ({failure})")
    return reader.digest, writer.digest


def parse_public_key(text: str) -> Recipient:
    """Read a public key; its checksum reveals typing errors."""
    try:
        return Recipient.from_str(text.strip())
    except pyrage.RecipientError:
        raise EngineError("This is not a public key of the kind age1... (X25519)") from None


def parse_private_key(text: str) -> Identity:
    """Read a private key from the text of a key file or from typed input."""
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    try:
        if len(lines) == 1:
            return Identity.from_str(lines[0])
    except pyrage.IdentityError:
        pass
    # Never quote the input here: it can be a real key with a typing error.
    raise EngineError("This is not a private key of the classic kind (X25519), or it contains a typing error")


def public_key(key: Identity) -> str:
    """Return the public key that belongs to a private key."""
    return str(key.to_public())


def new_key_file() -> tuple[str, str]:
    """Create a key pair. Return the public key and the text of a key file that the `age` program also reads."""
    key = Identity.generate()
    created = datetime.now(UTC).isoformat(timespec="seconds")
    return public_key(key), f"# created: {created}\n# public key: {public_key(key)}\n{key}\n"
