"""Ticket 01: vault CRUD, LRU selection and the usage log (ADR-0003/0006).

Selection is least-recently-used with weight as a tie-break. Redis is
deliberately absent in this ticket: there is no hot path yet (chat/transcription
arrive in tickets 02–05), and a cached ordering goes stale the moment
``last_used_at`` changes. The indexed Postgres query is the source of truth;
the Redis pointer can be added when a real hot path exists, without changing
this interface.

Failures are recorded as usage rows: 429/5xx/network errors cool a key down,
a client error (bad key/model) disables it until an admin reviews it. Skips
are logged too, so "why was this key not tried?" is answerable from the log.
"""

import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.llm.crypto import (
    MISSING,
    LlmCryptoError,
    decrypt_key,
    encrypt_key,
    key_hint,
)
from app.core.llm.providers import (
    ProviderClient,
    ProviderFailure,
    ProviderOp,
    ProviderResult,
    UnsupportedOperation,
)
from app.models.llm_key import (
    LlmApiKey,
    LlmCallOutcome,
    LlmProvider,
    LlmPurpose,
    LlmUsageLog,
)
from app.repositories.llm_key_repository import llm_key_repository
from app.repositories.llm_usage_repository import llm_usage_repository


def _is_skip(outcome: LlmCallOutcome) -> bool:
    return outcome in (LlmCallOutcome.skipped_cooldown, LlmCallOutcome.skipped_quota)


_PROBE_TEXT = "ping"


class LlmKeyError(Exception):
    """Vault error whose message is safe to show to an admin."""

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


class LlmKeyNotFound(LlmKeyError):
    """The referenced key row does not exist."""


class LlmConfigError(LlmKeyError):
    """The vault cannot encrypt or decrypt with the configured master key."""


class LlmUnavailable(LlmKeyError):
    """No usable key: exhausted quota, cooldown, disabled, or all failed."""


def _config_error(exc: LlmCryptoError) -> LlmConfigError:
    if exc.reason == MISSING:
        return LlmConfigError("Master encryption key is not configured.")
    return LlmConfigError("Master encryption key is invalid.")


@dataclass(frozen=True)
class ProbeStep:
    key_id: str
    key_hint: str
    outcome: LlmCallOutcome
    latency_ms: int | None = None
    error: str | None = None


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    call_id: str
    provider: LlmProvider
    steps: list[ProbeStep] = field(default_factory=list)
    key_hint: str | None = None
    model: str | None = None
    outcome: LlmCallOutcome | None = None
    latency_ms: int | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    error: str | None = None

    @property
    def skipped(self) -> list[ProbeStep]:
        return [s for s in self.steps if _is_skip(s.outcome)]


# --- Admin CRUD -------------------------------------------------------------


async def create_key(
    db: AsyncSession,
    *,
    provider: LlmProvider,
    model: str,
    secret: str,
    weight: int = 1,
    quota: int | None = None,
    is_active: bool = True,
) -> LlmApiKey:
    try:
        encrypted = encrypt_key(secret)
    except LlmCryptoError as exc:
        raise _config_error(exc) from None
    key = LlmApiKey(
        provider=provider,
        model=model,
        encrypted_key=encrypted,
        key_hint=key_hint(secret),
        weight=weight,
        quota=quota,
        is_active=is_active,
    )
    return await llm_key_repository.create(db, key)


async def list_keys(db: AsyncSession) -> list[LlmApiKey]:
    return await llm_key_repository.list_all(db)


async def update_key(
    db: AsyncSession,
    key_id: str,
    *,
    model: str | None = None,
    weight: int | None = None,
    quota: int | None = None,
    is_active: bool | None = None,
    secret: str | None = None,
    quota_set: bool = False,
) -> LlmApiKey:
    key = await llm_key_repository.get_by_id(db, key_id)
    if key is None:
        raise LlmKeyNotFound("Provider key not found.")
    if model is not None:
        key.model = model
    if weight is not None:
        key.weight = weight
    if quota_set:
        key.quota = quota
    if is_active is not None:
        key.is_active = is_active
    if secret is not None:
        try:
            key.encrypted_key = encrypt_key(secret)
        except LlmCryptoError as exc:
            raise _config_error(exc) from None
        key.key_hint = key_hint(secret)
        # A rotated credential is a fresh start: clear any quarantine.
        key.cooldown_until = None
    await db.flush()
    await db.refresh(key)
    return key


async def delete_key(db: AsyncSession, key_id: str) -> None:
    key = await llm_key_repository.get_by_id(db, key_id)
    if key is None:
        raise LlmKeyNotFound("Provider key not found.")
    await llm_key_repository.delete(db, key)


async def usage_log(
    db: AsyncSession,
    *,
    limit: int,
    offset: int,
    provider: LlmProvider | None = None,
) -> list[LlmUsageLog]:
    return await llm_usage_repository.list_recent(
        db, limit=limit, offset=offset, provider=provider
    )


# --- Selection and the probe ------------------------------------------------


def _record(
    db: AsyncSession,
    *,
    call_id: uuid.UUID,
    key: LlmApiKey,
    provider: LlmProvider,
    purpose: LlmPurpose,
    outcome: LlmCallOutcome,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    latency_ms: int | None = None,
    error: str | None = None,
) -> None:
    llm_usage_repository.add(
        db,
        LlmUsageLog(
            call_id=call_id,
            key_id=key.id,
            provider=provider,
            model=key.model,
            purpose=purpose,
            outcome=outcome,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            latency_ms=latency_ms,
            error=error,
        ),
    )


async def probe(
    db: AsyncSession,
    provider: LlmProvider,
    clients: Mapping[str, ProviderClient],
    *,
    purpose: LlmPurpose = LlmPurpose.test,
) -> ProbeResult:
    """Make one real call through the same selection path future callers use.

    Owns its transaction: a worker will call this without a request-scoped
    session, and usage rows must survive a failed call.
    """
    client = clients.get(provider.value)
    if client is None:
        raise LlmConfigError("Provider is not supported.")

    call_id = uuid.uuid4()
    selected_at = datetime.now(UTC)
    settings = get_settings()
    cooldown = timedelta(seconds=settings.LLM_KEY_COOLDOWN_SEC)
    steps: list[ProbeStep] = []

    for key, attempted_today in await llm_key_repository.candidates(db, provider):
        if key.cooldown_until is not None and key.cooldown_until > selected_at:
            _record(
                db,
                call_id=call_id,
                key=key,
                provider=provider,
                purpose=purpose,
                outcome=LlmCallOutcome.skipped_cooldown,
            )
            steps.append(
                ProbeStep(str(key.id), key.key_hint, LlmCallOutcome.skipped_cooldown)
            )
            continue
        if key.quota is not None and attempted_today >= key.quota:
            _record(
                db,
                call_id=call_id,
                key=key,
                provider=provider,
                purpose=purpose,
                outcome=LlmCallOutcome.skipped_quota,
            )
            steps.append(ProbeStep(str(key.id), key.key_hint, LlmCallOutcome.skipped_quota))
            continue

        # Every attempt gets its own timestamp: several failures in one probe
        # must still be ordered by least-recently-used on the next call.
        attempted_at = datetime.now(UTC)
        started = time.perf_counter()
        try:
            secret = decrypt_key(key.encrypted_key)
            tokens: ProviderResult = await client.call(
                ProviderOp(
                    kind=client.op_kind,
                    model=key.model,
                    text=_PROBE_TEXT,
                    max_tokens=settings.LLM_PROBE_MAX_TOKENS,
                ),
                secret,
            )
        except LlmCryptoError as exc:
            raise _config_error(exc) from None
        except UnsupportedOperation:
            raise
        except ProviderFailure as exc:
            latency = int((time.perf_counter() - started) * 1000)
            _record(
                db,
                call_id=call_id,
                key=key,
                provider=provider,
                purpose=purpose,
                outcome=exc.outcome,
                latency_ms=latency,
                error=exc.diagnostic,
            )
            key.last_used_at = attempted_at
            if exc.outcome == LlmCallOutcome.client_error:
                # A rejected credential or model will not heal by waiting.
                key.is_active = False
                key.cooldown_until = None
            else:
                key.cooldown_until = attempted_at + cooldown
            steps.append(ProbeStep(str(key.id), key.key_hint, exc.outcome, latency, exc.diagnostic))
            continue

        latency = int((time.perf_counter() - started) * 1000)
        _record(
            db,
            call_id=call_id,
            key=key,
            provider=provider,
            purpose=purpose,
            outcome=LlmCallOutcome.success,
            tokens_in=tokens.tokens_in,
            tokens_out=tokens.tokens_out,
            latency_ms=latency,
        )
        key.last_used_at = attempted_at
        steps.append(ProbeStep(str(key.id), key.key_hint, LlmCallOutcome.success, latency))
        await db.commit()
        return ProbeResult(
            ok=True,
            call_id=str(call_id),
            provider=provider,
            steps=steps,
            key_hint=key.key_hint,
            model=key.model,
            outcome=LlmCallOutcome.success,
            latency_ms=latency,
            tokens_in=tokens.tokens_in,
            tokens_out=tokens.tokens_out,
        )

    await db.commit()
    attempted = [step for step in steps if not _is_skip(step.outcome)]
    if attempted:
        # A provider was reached and failed: give the admin the classified
        # outcome instead of pretending the vault was empty.
        last = attempted[-1]
        return ProbeResult(
            ok=False,
            call_id=str(call_id),
            provider=provider,
            steps=steps,
            outcome=last.outcome,
            latency_ms=last.latency_ms,
            error=next((step.error for step in attempted if step.error), None),
        )
    raise LlmUnavailable("All AI provider keys are exhausted or disabled.")
