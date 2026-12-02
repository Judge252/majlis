"""Ticket 01: admin-only vault at the HTTP seam.

No provider key ever appears in a response, and every surface a
teacher/student can reach is closed. The provider registry is faked at the
dependency seam; Postgres is real.
"""

from collections.abc import Iterator
from typing import Any, cast

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.api import dependencies as deps
from app.core.llm.crypto import decrypt_key
from app.core.rate_limit import LIMITED_ENDPOINTS
from app.models.llm_key import LlmApiKey, LlmCallOutcome, LlmUsageLog
from app.models.user import Role
from tests.fakes import FakeProviderClient
from tests.helpers import create_llm_key, create_user_in_db, login, open_db_session

ADMIN_EMAIL = "vault-admin@example.com"
PASSWORD = "admin12345"


@pytest.fixture
async def admin_headers(client: AsyncClient) -> dict[str, str]:
    await create_user_in_db(ADMIN_EMAIL, PASSWORD, role=Role.admin)
    tokens = await login(client, ADMIN_EMAIL, PASSWORD)
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
def fake_provider(client: AsyncClient) -> Iterator[FakeProviderClient]:
    fake = FakeProviderClient()
    app = cast(Any, client._transport).app

    async def override() -> dict[str, FakeProviderClient]:
        return {"groq": fake, "openrouter": fake, "gemini": fake}

    app.dependency_overrides[deps.get_llm_provider_clients] = override
    try:
        yield fake
    finally:
        app.dependency_overrides.pop(deps.get_llm_provider_clients, None)


async def test_admin_can_add_rotate_disable_and_delete_without_the_secret_leaking(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    created = await client.post(
        "/api/v1/admin/llm-keys",
        json={
            "provider": "groq",
            "model": "llama-3.3-70b-versatile",
            "api_key": "gsk_super-secret-1234",
            "weight": 2,
            "quota": 50,
        },
        headers=admin_headers,
    )
    assert created.status_code == 201, created.text
    key = created.json()
    assert key["key_hint"] == "1234"
    assert key["weight"] == 2
    assert key["quota"] == 50
    assert "gsk_super-secret-1234" not in created.text
    assert "encrypted_key" not in key

    listed = await client.get("/api/v1/admin/llm-keys", headers=admin_headers)
    assert listed.status_code == 200
    assert listed.json()["keys"] == [key]

    async with open_db_session() as db:
        row = (await db.execute(select(LlmApiKey))).scalar_one()
        assert row.encrypted_key != "gsk_super-secret-1234"
        assert decrypt_key(row.encrypted_key) == "gsk_super-secret-1234"

    rotated = await client.patch(
        f"/api/v1/admin/llm-keys/{key['id']}",
        json={"api_key": "gsk_rotated-secret-9999", "quota": None},
        headers=admin_headers,
    )
    assert rotated.status_code == 200, rotated.text
    assert rotated.json()["key_hint"] == "9999"
    assert rotated.json()["quota"] is None
    assert "gsk_rotated-secret-9999" not in rotated.text

    disabled = await client.patch(
        f"/api/v1/admin/llm-keys/{key['id']}",
        json={"is_active": False},
        headers=admin_headers,
    )
    assert disabled.json()["is_active"] is False

    deleted = await client.delete(
        f"/api/v1/admin/llm-keys/{key['id']}", headers=admin_headers
    )
    assert deleted.status_code == 204
    assert (await client.get("/api/v1/admin/llm-keys", headers=admin_headers)).json()["keys"] == []

    missing = await client.delete(
        f"/api/v1/admin/llm-keys/{key['id']}", headers=admin_headers
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Provider key not found."


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/v1/admin/llm-keys"),
        ("post", "/api/v1/admin/llm-keys"),
        ("patch", "/api/v1/admin/llm-keys/some-id"),
        ("delete", "/api/v1/admin/llm-keys/some-id"),
        ("get", "/api/v1/admin/llm-keys/usage"),
        ("post", "/api/v1/admin/llm-keys/test"),
    ],
)
async def test_only_admins_can_reach_the_vault(
    client: AsyncClient, method: str, path: str
) -> None:
    body = {"json": {}} if method in {"post", "patch"} else {}
    r = await getattr(client, method)(path, **body)
    assert r.status_code == 401

    for email, role in (
        ("teacher@example.com", Role.teacher),
        ("student@example.com", Role.student),
    ):
        await create_user_in_db(email, PASSWORD, role=role)
        tokens = await login(client, email, PASSWORD)
        headers = {"Authorization": f"Bearer {tokens['access_token']}"}
        r = await getattr(client, method)(path, headers=headers, **body)
        assert r.status_code == 403


async def test_test_action_makes_a_real_call_and_writes_a_usage_row(
    client: AsyncClient, admin_headers: dict[str, str], fake_provider: FakeProviderClient
) -> None:
    await create_llm_key(secret="gsk_aaaa-1111")
    await create_llm_key(
        secret="gsk_bbbb-2222",
        cooldown_until=None,
    )

    r = await client.post(
        "/api/v1/admin/llm-keys/test", json={"provider": "groq"}, headers=admin_headers
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["key_hint"] == "1111"
    assert body["tokens_in"] == 4
    assert body["call_id"]

    log = await client.get("/api/v1/admin/llm-keys/usage", headers=admin_headers)
    entries = log.json()["entries"]
    assert len(entries) == 1
    assert entries[0]["outcome"] == "success"
    assert entries[0]["purpose"] == "test"
    assert entries[0]["call_id"] == body["call_id"]
    assert entries[0]["model"] == "llama-3.3-70b-versatile"


async def test_failing_key_is_skipped_on_the_next_probe(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    await create_llm_key(secret="gsk_aaaa-1111")
    await create_llm_key(secret="gsk_bbbb-2222")
    app = cast(Any, client._transport).app
    first = FakeProviderClient(outcomes={"gsk_aaaa-1111": LlmCallOutcome.rate_limited})

    async def failing() -> dict[str, FakeProviderClient]:
        return {"groq": first}

    app.dependency_overrides[deps.get_llm_provider_clients] = failing  # type: ignore[assignment]
    r = await client.post(
        "/api/v1/admin/llm-keys/test", json={"provider": "groq"}, headers=admin_headers
    )
    assert r.status_code == 200, r.text
    assert r.json()["key_hint"] == "2222"

    healthy = FakeProviderClient()
    app.dependency_overrides[deps.get_llm_provider_clients] = (  # type: ignore[assignment]
        lambda: {"groq": healthy}
    )
    r = await client.post(
        "/api/v1/admin/llm-keys/test", json={"provider": "groq"}, headers=admin_headers
    )
    assert r.status_code == 200, r.text
    assert [s["outcome"] for s in r.json()["skipped"]] == ["skipped_cooldown"]
    assert r.json()["skipped"][0]["key_hint"] == "1111"
    app.dependency_overrides.pop(deps.get_llm_provider_clients, None)

    async with open_db_session() as db:
        rows = (await db.execute(select(LlmUsageLog))).scalars().all()
    assert LlmCallOutcome.rate_limited in [row.outcome for row in rows]
    assert LlmCallOutcome.skipped_cooldown in [row.outcome for row in rows]


async def test_all_keys_exhausted_returns_the_catalogued_busy_detail(
    client: AsyncClient, admin_headers: dict[str, str], fake_provider: FakeProviderClient
) -> None:
    r = await client.post(
        "/api/v1/admin/llm-keys/test", json={"provider": "groq"}, headers=admin_headers
    )
    assert r.status_code == 503
    assert r.json()["detail"] == "All AI provider keys are exhausted or disabled."


async def test_bad_key_returns_a_classified_failure_not_the_busy_error(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    await create_llm_key(secret="gsk_aaaa-1111")
    app = cast(Any, client._transport).app
    fake = FakeProviderClient(outcomes={"gsk_aaaa-1111": LlmCallOutcome.client_error})

    async def override() -> dict[str, FakeProviderClient]:
        return {"groq": fake}

    app.dependency_overrides[deps.get_llm_provider_clients] = override  # type: ignore[assignment]
    r = await client.post(
        "/api/v1/admin/llm-keys/test", json={"provider": "groq"}, headers=admin_headers
    )
    app.dependency_overrides.pop(deps.get_llm_provider_clients, None)

    assert r.status_code == 200, r.text
    assert r.json()["ok"] is False
    assert r.json()["outcome"] == "client_error"


async def test_short_api_key_is_rejected(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    r = await client.post(
        "/api/v1/admin/llm-keys",
        json={"provider": "groq", "model": "m", "api_key": "short"},
        headers=admin_headers,
    )
    assert r.status_code == 422


def test_probe_endpoint_is_rate_limited_on_the_client_key() -> None:
    assert LIMITED_ENDPOINTS["/api/v1/admin/llm-keys/test"] == 10
