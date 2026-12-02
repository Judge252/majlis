"""Provider adapters for the vault (ADR-0006).

One small operation interface is shared by every call path: ticket 01 uses
``chat`` and ``embed`` for the key probe, ticket 02 adds ``transcribe``
without changing the interface the vault service calls. Each adapter declares
the operation it supports, so the registry and the dispatch map are the same
source of truth. All provider traffic goes through these adapters; nothing
else in the app knows a provider URL.

Secrets travel in headers only (never in a URL query string), and any
diagnostic kept for the admin log is redacted on every surface: response
body, URL and transport exception text.
"""

from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import quote

import httpx

from app.core.config import get_settings
from app.models.llm_key import LlmCallOutcome


@dataclass(frozen=True)
class ProviderOp:
    """A provider-agnostic request. Ticket 02 extends ``kind`` with
    ``transcribe``; callers and the usage log need no change."""

    kind: Literal["chat", "embed"]
    model: str
    text: str
    max_tokens: int = 8


@dataclass(frozen=True)
class ProviderResult:
    tokens_in: int | None = None
    tokens_out: int | None = None


class UnsupportedOperation(Exception):
    """This adapter cannot perform the operation. A code error, not a key
    failure: it must never disable a key."""


class ProviderFailure(Exception):
    """A classified provider attempt that failed."""

    def __init__(self, outcome: LlmCallOutcome, diagnostic: str) -> None:
        self.outcome = outcome
        self.diagnostic = diagnostic
        super().__init__(diagnostic)


class ProviderClient(Protocol):
    op_kind: Literal["chat", "embed"]

    async def call(self, op: ProviderOp, api_key: str) -> ProviderResult: ...


def redact(value: str, api_key: str) -> str:
    """Remove the secret from any text before it is stored or returned.

    Over-encoded spellings matter: a provider (or an httpx exception) can
    echo the key URL-encoded with ``_`` written as ``%5F``.
    """
    forms = {
        api_key,
        api_key.replace("_", "%5F"),
        api_key.replace("_", "%5f"),
        quote(api_key, safe=""),
    }
    for form in forms:
        if form:
            value = value.replace(form, "[redacted]")
    return value[:500]


def _status_outcome(status: int) -> LlmCallOutcome:
    if status == 429:
        return LlmCallOutcome.rate_limited
    if status >= 500:
        return LlmCallOutcome.provider_error
    return LlmCallOutcome.client_error


def _tokens(data: dict[str, Any]) -> tuple[int | None, int | None]:
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None, None
    incoming = usage.get("prompt_tokens")
    outgoing = usage.get("completion_tokens")
    return (
        incoming if isinstance(incoming, int) else None,
        outgoing if isinstance(outgoing, int) else None,
    )


async def _post_and_classify(
    *,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    api_key: str,
    transport: httpx.AsyncBaseTransport | None,
) -> dict[str, Any]:
    """The one HTTP boundary: classify failures and redact diagnostics once."""
    async with httpx.AsyncClient(
        transport=transport or httpx.AsyncHTTPTransport(),
        timeout=get_settings().LLM_HTTP_TIMEOUT_SEC,
    ) as http:
        try:
            response = await http.post(url, json=payload, headers=headers)
        except httpx.TimeoutException:
            raise ProviderFailure(
                LlmCallOutcome.network_error, redact("Provider timed out.", api_key)
            ) from None
        except httpx.TransportError as exc:
            raise ProviderFailure(
                LlmCallOutcome.network_error, redact(str(exc), api_key)
            ) from None
    if response.status_code >= 400:
        raise ProviderFailure(
            _status_outcome(response.status_code), redact(response.text, api_key)
        )
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class OpenAiCompatibleClient:
    """Groq and OpenRouter share the OpenAI chat-completions shape."""

    op_kind: Literal["chat", "embed"] = "chat"

    def __init__(
        self,
        *,
        base_url: str,
        name: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._name = name
        self._transport = transport

    async def call(self, op: ProviderOp, api_key: str) -> ProviderResult:
        if op.kind != self.op_kind:
            raise UnsupportedOperation(f"{self._name} cannot handle {op.kind}.")
        data = await _post_and_classify(
            url=f"{self._base_url}/chat/completions",
            payload={
                "model": op.model,
                "messages": [{"role": "user", "content": op.text}],
                "max_tokens": op.max_tokens,
            },
            headers={"Authorization": f"Bearer {api_key}"},
            api_key=api_key,
            transport=self._transport,
        )
        tokens_in, tokens_out = _tokens(data)
        return ProviderResult(tokens_in=tokens_in, tokens_out=tokens_out)


class GeminiClient:
    """Gemini embeddings. The key goes in a header, never in the URL."""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
    op_kind: Literal["chat", "embed"] = "embed"

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def call(self, op: ProviderOp, api_key: str) -> ProviderResult:
        if op.kind != self.op_kind:
            raise UnsupportedOperation(f"Gemini cannot handle {op.kind}.")
        await _post_and_classify(
            url=f"{self.BASE_URL}/{quote(op.model, safe='')}:embedContent",
            payload={"content": {"parts": [{"text": op.text}]}},
            headers={"x-goog-api-key": api_key},
            api_key=api_key,
            transport=self._transport,
        )
        # embedContent has no token usage in its response.
        return ProviderResult()


def build_provider_clients() -> dict[str, ProviderClient]:
    """Production registry; tests replace this dependency with fakes."""
    return {
        "groq": OpenAiCompatibleClient(
            base_url="https://api.groq.com/openai/v1", name="Groq"
        ),
        "openrouter": OpenAiCompatibleClient(
            base_url="https://openrouter.ai/api/v1", name="OpenRouter"
        ),
        "gemini": GeminiClient(),
    }
