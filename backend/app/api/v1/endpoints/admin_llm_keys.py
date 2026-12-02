from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Query, status

from app.api.dependencies import AdminDep, DbDep, LlmClientsDep
from app.models.llm_key import LlmApiKey, LlmUsageLog
from app.schemas.llm_keys import (
    LlmKeyCreateIn,
    LlmKeyListOut,
    LlmKeyOut,
    LlmKeyUpdateIn,
    LlmTestIn,
    LlmTestOut,
    LlmUsageListOut,
    LlmUsageOut,
    ProbeStepOut,
)
from app.services import llm_key_service
from app.services.llm_key_service import LlmConfigError, LlmKeyNotFound, LlmUnavailable

router = APIRouter(prefix="/admin/llm-keys", tags=["admin-llm-keys"])


def _key_out(key: LlmApiKey) -> LlmKeyOut:
    return LlmKeyOut(
        id=str(key.id),
        provider=key.provider,
        model=key.model,
        key_hint=key.key_hint,
        weight=key.weight,
        is_active=key.is_active,
        quota=key.quota,
        last_used_at=key.last_used_at,
        cooldown_until=key.cooldown_until,
        created_at=key.created_at,
    )


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Provider key not found.")


@router.get("", response_model=LlmKeyListOut)
async def list_keys(db: DbDep, _admin: AdminDep) -> LlmKeyListOut:
    return LlmKeyListOut(keys=[_key_out(k) for k in await llm_key_service.list_keys(db)])


@router.post("", status_code=status.HTTP_201_CREATED, response_model=LlmKeyOut)
async def create_key(db: DbDep, _admin: AdminDep, data: LlmKeyCreateIn) -> LlmKeyOut:
    try:
        key = await llm_key_service.create_key(
            db,
            provider=data.provider,
            model=data.model,
            secret=data.api_key,
            weight=data.weight,
            quota=data.quota,
            is_active=data.is_active,
        )
    except LlmConfigError as exc:
        raise HTTPException(status_code=500, detail=exc.message) from None
    return _key_out(key)


@router.get("/usage", response_model=LlmUsageListOut)
async def usage(
    db: DbDep,
    _admin: AdminDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LlmUsageListOut:
    entries = await llm_key_service.usage_log(db, limit=limit, offset=offset)
    return LlmUsageListOut(entries=[_usage_out(row) for row in entries])


@router.post("/test", response_model=LlmTestOut)
async def test_key(
    db: DbDep, _admin: AdminDep, clients: LlmClientsDep, data: LlmTestIn
) -> LlmTestOut:
    try:
        result = await llm_key_service.probe(db, data.provider, clients)
    except LlmUnavailable as exc:
        raise HTTPException(status_code=503, detail=exc.message) from None
    except LlmConfigError as exc:
        raise HTTPException(status_code=500, detail=exc.message) from None
    return LlmTestOut(
        ok=result.ok,
        call_id=result.call_id,
        provider=result.provider,
        key_hint=result.key_hint,
        model=result.model,
        outcome=result.outcome,
        latency_ms=result.latency_ms,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
        error=result.error,
        skipped=[
            ProbeStepOut(
                key_id=s.key_id,
                key_hint=s.key_hint,
                outcome=s.outcome,
                latency_ms=s.latency_ms,
                error=s.error,
            )
            for s in result.skipped
        ],
    )


@router.patch("/{key_id}", response_model=LlmKeyOut)
async def update_key(
    db: DbDep, _admin: AdminDep, key_id: Annotated[str, Path()], data: LlmKeyUpdateIn
) -> LlmKeyOut:
    try:
        key = await llm_key_service.update_key(
            db,
            key_id,
            model=data.model,
            weight=data.weight,
            quota=data.quota,
            is_active=data.is_active,
            secret=data.api_key,
            quota_set="quota" in data.model_fields_set,
        )
    except LlmKeyNotFound:
        raise _not_found() from None
    except LlmConfigError as exc:
        raise HTTPException(status_code=500, detail=exc.message) from None
    return _key_out(key)


@router.delete("/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_key(
    db: DbDep, _admin: AdminDep, key_id: Annotated[str, Path()]
) -> None:
    try:
        await llm_key_service.delete_key(db, key_id)
    except LlmKeyNotFound:
        raise _not_found() from None


def _usage_out(row: LlmUsageLog) -> LlmUsageOut:
    return LlmUsageOut(
        id=str(row.id),
        call_id=str(row.call_id),
        key_id=str(row.key_id) if row.key_id is not None else None,
        provider=row.provider,
        model=row.model,
        purpose=row.purpose,
        outcome=row.outcome,
        tokens_in=row.tokens_in,
        tokens_out=row.tokens_out,
        latency_ms=row.latency_ms,
        error=row.error,
        created_at=row.created_at,
    )
