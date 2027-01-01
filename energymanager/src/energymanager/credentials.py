"""Local encrypted credentials. Only the wrapped key belongs in application backups."""
from __future__ import annotations

import base64
import binascii
import json
import os
import secrets
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

FORMAT = b"EM-credentials-v1"
# AES-256 key wrapped with a 12-byte nonce and a 16-byte authentication tag.
WRAPPED_SIZE = 12 + 32 + 16


def seal(key: bytes, data: bytes, context: bytes) -> bytes:
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, data, context)


def unseal(key: bytes, data: bytes, context: bytes) -> bytes:
    return AESGCM(key).decrypt(data[:12], data[12:], context)


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    output = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(output.name)
    try:
        with output as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if os.name == "posix":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


class Credentials:
    def __init__(self, directory: Path, *, defer_creation: bool = False) -> None:
        self.path = directory / "credentials.enc"
        self.lock = RLock()
        self._data: dict[str, Any] = {}
        self._key = b""
        self._pending = b""
        self.locked = False
        try:
            blob = self.path.read_bytes()
        except FileNotFoundError:
            if not defer_creation:
                self.initialize()
            return
        self._wrapped = blob[:WRAPPED_SIZE]
        try:
            local = self._local_path.read_bytes()
            self._unlock(local[:32], blob)
            self._pending = local[32:]
        except (FileNotFoundError, InvalidTag, ValueError):
            # A restored backup must never silently replace the encrypted original.
            self._key = b""
            self.locked = True

    @property
    def _local_path(self) -> Path:
        return self.path.parent / "credential-keys" / sha256(self._wrapped).hexdigest()

    def initialize(self) -> None:
        with self.lock:
            if not self._key and not self.locked:
                self._create()

    def _create(self) -> None:
        key, recovery = secrets.token_bytes(32), secrets.token_bytes(32)
        wrapped = seal(recovery, key, FORMAT)
        # A distinct filename keeps the previous pair usable until the atomic switch.
        local = self.path.parent / "credential-keys" / sha256(wrapped).hexdigest()
        atomic_write(local, key + recovery)
        atomic_write(self.path, wrapped + seal(key, b"{}", FORMAT + wrapped))
        self._wrapped, self._key, self._pending, self._data = wrapped, key, recovery, {}
        self.locked = False

    def _unlock(self, key: bytes, blob: bytes) -> None:
        data = unseal(key, blob[WRAPPED_SIZE:], FORMAT + self._wrapped)
        self._data = json.loads(data)
        self._key = key

    @property
    def pending(self) -> bool:
        return bool(self._pending)

    def recovery_key(self) -> str:
        with self.lock:
            if not self.pending:
                raise ValueError("No recovery key awaiting confirmation.")
            return base64.urlsafe_b64encode(self._pending).decode("ascii")

    def acknowledge(self, key: str) -> None:
        with self.lock:
            if not secrets.compare_digest(self.recovery_key().encode(), key.strip().encode()):
                raise ValueError("Check the recovery key you saved.")
            atomic_write(self._local_path, self._key)
            self._pending = b""

    def recover(self, key: str) -> None:
        with self.lock:
            if not self.locked:
                raise ValueError("Credentials are already available.")
            try:
                recovery = base64.b64decode(key.strip(), altchars=b"-_", validate=True)
                if len(recovery) != 32:
                    raise ValueError
                local = unseal(recovery, self._wrapped, FORMAT)
                self._unlock(local, self.path.read_bytes())
            except (InvalidTag, ValueError, binascii.Error):
                raise ValueError("Check your recovery key and backup.") from None
            try:
                atomic_write(self._local_path, local)
                self.locked = False
            except OSError:
                self._key, self._data = b"", {}
                raise

    def reset(self) -> None:
        with self.lock:
            if not self.locked:
                raise ValueError("Credentials are already available.")
            self._create()

    def get(self, name: str, default: Any = None) -> Any:
        with self.lock:
            if self.locked:
                raise ValueError("Recover credentials first.")
            return deepcopy(self._data.get(name, default))

    def put(self, name: str, value: Any) -> None:
        with self.lock:
            if self.get(name) == value:
                return
            self.initialize()
            updated = {**self._data, name: deepcopy(value)}
            payload = json.dumps(updated, allow_nan=False).encode()
            context = FORMAT + self._wrapped
            ciphertext = seal(self._key, payload, context)
            atomic_write(self.path, self._wrapped + ciphertext)
            stored = self.path.read_bytes()
            if stored != self._wrapped + ciphertext:
                raise OSError("Credential file changed during save.")
            self._data = json.loads(unseal(self._key, stored[WRAPPED_SIZE:], context))
