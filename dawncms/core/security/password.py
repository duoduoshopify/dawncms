"""Password hashing with Argon2id + seamless legacy PBKDF2-SHA256 verification."""

from __future__ import annotations

import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

_PH = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)
_LEGACY_ITERATIONS = 100_000


def hash_password(password: str) -> str:
    return _PH.hash(password)


def verify_password(password: str, stored_hash: str) -> tuple[bool, bool]:
    """Verify password and indicate whether hash should be transparently upgraded.

    Returns (is_valid, needs_rehash).
    """
    if not stored_hash or not password:
        return False, False

    if stored_hash.startswith("$argon2"):
        try:
            _PH.verify(stored_hash, password)
            return True, _PH.check_needs_rehash(stored_hash)
        except (VerifyMismatchError, InvalidHashError):
            return False, False

    # Backward compatibility with DawnCMS v1 PBKDF2 format: `<hex_salt>$<hex_digest>`
    if "$" in stored_hash:
        try:
            salt_hex, expected_hex = stored_hash.split("$", 1)
            digest = hashlib.pbkdf2_hmac(
                "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), _LEGACY_ITERATIONS
            ).hex()
            if secrets.compare_digest(digest, expected_hex):
                return True, True
        except ValueError:
            return False, False
    return False, False
