"""Fernet encryption for provider API keys (ADR-0003).

The master key is the only provider-related secret in the environment. The
first key in a comma-separated list encrypts; all keys decrypt, so rotating
the master key is a config change and old rows stay readable.

Nothing here touches the database or the network: the caller holds the
plaintext only for the duration of one provider call, in worker memory once
ticket 02's worker exists (see ADR-0018 for the temporary API probe).
"""

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.core.config import get_settings

MISSING = "missing"
INVALID = "invalid"


class LlmCryptoError(Exception):
    """Master-key misconfiguration. `reason` is internal, never a client detail."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def _fernet() -> MultiFernet:
    raw = get_settings().MASTER_ENCRYPTION_KEY.strip()
    if not raw:
        raise LlmCryptoError(MISSING)
    keys = [part.strip() for part in raw.split(",") if part.strip()]
    if not keys:
        raise LlmCryptoError(MISSING)
    try:
        return MultiFernet([Fernet(key.encode()) for key in keys])
    except (ValueError, TypeError):
        raise LlmCryptoError(INVALID) from None


def encrypt_key(secret: str) -> str:
    return _fernet().encrypt(secret.encode()).decode()


def decrypt_key(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise LlmCryptoError(INVALID) from None


def key_hint(secret: str) -> str:
    """Last four characters of the plaintext, stored so the UI can identify a
    key without decrypting it. A Fernet token's tail is padding, not the key."""
    return secret[-4:]
