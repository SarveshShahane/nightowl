"""Encryption at rest for integration refresh tokens.

An integration refresh token is a bearer credential for the user's entire
mailbox. It must never be stored in plaintext or returned by any API response.
"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.core.config.settings import settings


def _fernet() -> Fernet:
    digest = hashlib.sha256(settings.token_encryption_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_token(raw: str) -> str:
    return _fernet().encrypt(raw.encode("utf-8")).decode("ascii")


def decrypt_token(encrypted: str) -> str | None:
    try:
        return _fernet().decrypt(encrypted.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


def mask_token(encrypted: str | None) -> str | None:
    """For diagnostics only: never expose the value itself."""
    if not encrypted:
        return None
    return f"••••••{hashlib.sha256(encrypted.encode()).hexdigest()[:6]}"
