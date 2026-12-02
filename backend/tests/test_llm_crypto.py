"""Ticket 01: provider keys are Fernet-encrypted with a rotated master key.

The master key is the only provider-related secret in the environment. Tests
generate their own key, so no real secret is ever written to the repo.
"""

import pytest
from cryptography.fernet import Fernet

from app.core.llm.crypto import LlmCryptoError, decrypt_key, encrypt_key, key_hint


@pytest.fixture
def master_key(monkeypatch: pytest.MonkeyPatch) -> str:
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", key)
    return key


def test_encrypt_decrypt_round_trip_and_hint_from_plaintext(master_key: str) -> None:
    raw = "gsk_super-secret-value-1234"

    token = encrypt_key(raw)

    assert token != raw
    assert raw not in token
    assert decrypt_key(token) == raw
    assert key_hint(raw) == "1234"


def test_master_key_rotation_decrypts_keys_written_with_the_previous_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = Fernet.generate_key().decode()
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", old)
    token = encrypt_key("gsk_written-before-rotation")

    new = Fernet.generate_key().decode()
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", f"{new},{old}")

    assert decrypt_key(token) == "gsk_written-before-rotation"
    assert "gsk_written-before-rotation" not in encrypt_key("gsk_written-after-rotation")


def test_missing_master_key_fails_at_use_not_import(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "")

    with pytest.raises(LlmCryptoError) as exc:
        encrypt_key("gsk_anything")

    assert exc.value.reason == "missing"


def test_invalid_master_key_fails_at_use_not_import(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MASTER_ENCRYPTION_KEY", "not-a-fernet-key")

    with pytest.raises(LlmCryptoError) as exc:
        decrypt_key("garbage-token")

    assert exc.value.reason == "invalid"
