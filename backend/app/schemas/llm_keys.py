from datetime import datetime

from pydantic import BaseModel, Field

from app.models.llm_key import LlmCallOutcome, LlmProvider, LlmPurpose


class LlmKeyCreateIn(BaseModel):
    provider: LlmProvider
    model: str = Field(min_length=1, max_length=120)
    api_key: str = Field(min_length=8, max_length=500)
    weight: int = Field(default=1, ge=1)
    quota: int | None = Field(default=None, ge=1)
    is_active: bool = True


class LlmKeyUpdateIn(BaseModel):
    model: str | None = Field(default=None, min_length=1, max_length=120)
    api_key: str | None = Field(default=None, min_length=8, max_length=500)
    weight: int | None = Field(default=None, ge=1)
    quota: int | None = Field(default=None, ge=1)
    is_active: bool | None = None


class LlmKeyOut(BaseModel):
    id: str
    provider: LlmProvider
    model: str
    key_hint: str
    weight: int
    is_active: bool
    quota: int | None
    last_used_at: datetime | None
    cooldown_until: datetime | None
    created_at: datetime


class LlmKeyListOut(BaseModel):
    keys: list[LlmKeyOut]


class LlmTestIn(BaseModel):
    provider: LlmProvider


class ProbeStepOut(BaseModel):
    key_id: str
    key_hint: str
    outcome: LlmCallOutcome
    latency_ms: int | None
    error: str | None


class LlmTestOut(BaseModel):
    ok: bool
    call_id: str
    provider: LlmProvider
    key_hint: str | None
    model: str | None
    outcome: LlmCallOutcome | None
    latency_ms: int | None
    tokens_in: int | None
    tokens_out: int | None
    error: str | None
    skipped: list[ProbeStepOut]


class LlmUsageOut(BaseModel):
    id: str
    call_id: str
    key_id: str | None
    provider: LlmProvider
    model: str
    purpose: LlmPurpose
    outcome: LlmCallOutcome
    tokens_in: int | None
    tokens_out: int | None
    latency_ms: int | None
    error: str | None
    created_at: datetime


class LlmUsageListOut(BaseModel):
    entries: list[LlmUsageOut]
