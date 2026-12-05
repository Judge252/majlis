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

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import quote

import httpx

from app.core.config import get_settings
from app.models.llm_key import LlmCallOutcome


@dataclass(frozen=True)
class ProviderSegment:
    """One timed caption line returned by a speech-to-text provider."""

    start: float
    end: float
    text: str


@dataclass(frozen=True)
class ProviderOp:
    """A provider-agnostic request.

    ``chat`` and ``embed`` use ``text``; ``transcribe`` uses ``audio_path``.
    Every field a caller does not need keeps a safe default so the ticket-01
    probe call sites stay unchanged.
    """

    kind: Literal["chat", "embed", "transcribe"]
    model: str
    text: str = ""
    max_tokens: int = 8
    audio_path: str | None = None
    language: str | None = None
    temperature: float | None = None
    timeout_sec: float | None = None
    json_mode: bool = False


@dataclass(frozen=True)
class ProviderResult:
    tokens_in: int | None = None
    tokens_out: int | None = None
    text: str | None = None
    segments: tuple[ProviderSegment, ...] = field(default_factory=tuple)
    duration: float | None = None


class UnsupportedOperation(Exception):
    """This adapter cannot perform the operation. A code error, not a key
    failure: it must never disable a key."""


class ProviderFailure(Exception):
    """A classified provider attempt that failed."""

    def __init__(self, outcome: LlmCallOutcome, diagnostic: str) -> None:
        self.outcome = outcome
        self.diagnostic = diagnostic
        super().__init__(diagnostic)


class ProviderPayloadTooLarge(ProviderFailure):
    """HTTP 413: the request body is over the provider's upload limit.

    The credential is fine, so the vault must not cool it down or disable it;
    the caller (the transcription worker) maps this to ``audio_chunk_too_large``.
    """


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


def _message_text(data: dict[str, Any]) -> str | None:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    return content if isinstance(content, str) else None


async def _request_and_classify(
    *,
    url: str,
    headers: dict[str, str],
    api_key: str,
    transport: httpx.AsyncBaseTransport | None,
    timeout: float | None = None,
    json: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
    files: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The one HTTP boundary: classify failures and redact diagnostics once."""
    async with httpx.AsyncClient(
        transport=transport or httpx.AsyncHTTPTransport(),
        timeout=timeout or get_settings().LLM_HTTP_TIMEOUT_SEC,
    ) as http:
        try:
            response = await http.post(
                url, json=json, data=data, files=files, headers=headers
            )
        except httpx.TimeoutException:
            raise ProviderFailure(
                LlmCallOutcome.network_error, redact("Provider timed out.", api_key)
            ) from None
        except httpx.TransportError as exc:
            raise ProviderFailure(
                LlmCallOutcome.network_error, redact(str(exc), api_key)
            ) from None
    if response.status_code == 413:
        raise ProviderPayloadTooLarge(
            LlmCallOutcome.client_error,
            redact(response.text or "Payload too large.", api_key),
        )
    if response.status_code >= 400:
        raise ProviderFailure(
            _status_outcome(response.status_code), redact(response.text, api_key)
        )
    try:
        payload = response.json()
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


async def _post_and_classify(
    *,
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    api_key: str,
    transport: httpx.AsyncBaseTransport | None,
    timeout: float | None = None,
) -> dict[str, Any]:
    return await _request_and_classify(
        url=url,
        json=payload,
        headers=headers,
        api_key=api_key,
        transport=transport,
        timeout=timeout,
    )


class OpenAiCompatibleClient:
    """Groq and OpenRouter share the OpenAI chat-completions shape.

    Only Groq also serves ``/audio/transcriptions``; the flag keeps an
    unsupported operation a code error instead of a key failure.
    """

    op_kind: Literal["chat", "embed"] = "chat"

    def __init__(
        self,
        *,
        base_url: str,
        name: str,
        transport: httpx.AsyncBaseTransport | None = None,
        supports_transcribe: bool = False,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._name = name
        self._transport = transport
        self._supports_transcribe = supports_transcribe

    async def call(self, op: ProviderOp, api_key: str) -> ProviderResult:
        if op.kind == "transcribe":
            return await self._transcribe(op, api_key)
        if op.kind != self.op_kind:
            raise UnsupportedOperation(f"{self._name} cannot handle {op.kind}.")
        payload: dict[str, Any] = {
            "model": op.model,
            "messages": [{"role": "user", "content": op.text}],
            "max_tokens": op.max_tokens,
        }
        if op.temperature is not None:
            payload["temperature"] = op.temperature
        if op.json_mode:
            payload["response_format"] = {"type": "json_object"}
        data = await _post_and_classify(
            url=f"{self._base_url}/chat/completions",
            payload=payload,
            headers={"Authorization": f"Bearer {api_key}"},
            api_key=api_key,
            transport=self._transport,
            timeout=op.timeout_sec,
        )
        tokens_in, tokens_out = _tokens(data)
        return ProviderResult(
            tokens_in=tokens_in, tokens_out=tokens_out, text=_message_text(data)
        )

    async def _transcribe(self, op: ProviderOp, api_key: str) -> ProviderResult:
        if not self._supports_transcribe:
            raise UnsupportedOperation(f"{self._name} cannot handle transcribe.")
        if not op.audio_path:
            raise UnsupportedOperation("Transcription needs an audio file.")
        path = Path(op.audio_path)
        audio = await asyncio.to_thread(path.read_bytes)
        fields: dict[str, Any] = {
            "model": op.model,
            "response_format": "verbose_json",
        }
        if op.language:
            fields["language"] = op.language
        if op.temperature is not None:
            fields["temperature"] = str(op.temperature)
        data = await _request_and_classify(
            url=f"{self._base_url}/audio/transcriptions",
            headers={"Authorization": f"Bearer {api_key}"},
            api_key=api_key,
            transport=self._transport,
            timeout=op.timeout_sec,
            data=fields,
            files={"file": (path.name, audio, "audio/mpeg")},
        )
        raw_segments = data.get("segments")
        segments: list[ProviderSegment] = []
        if isinstance(raw_segments, list):
            for item in raw_segments:
                if not isinstance(item, dict):
                    continue
                start = item.get("start")
                end = item.get("end")
                text = item.get("text")
                if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
                    continue
                if not isinstance(text, str):
                    continue
                segments.append(
                    ProviderSegment(start=float(start), end=float(end), text=text.strip())
                )
        duration = data.get("duration")
        return ProviderResult(
            text=str(data.get("text") or ""),
            segments=tuple(segments),
            duration=float(duration) if isinstance(duration, (int, float)) else None,
        )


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
            timeout=op.timeout_sec,
        )
        # embedContent has no token usage in its response.
        return ProviderResult()


def build_provider_clients() -> dict[str, ProviderClient]:
    """Production registry; tests replace this dependency with fakes."""
    return {
        "groq": OpenAiCompatibleClient(
            base_url="https://api.groq.com/openai/v1",
            name="Groq",
            supports_transcribe=True,
        ),
        "openrouter": OpenAiCompatibleClient(
            base_url="https://openrouter.ai/api/v1", name="OpenRouter"
        ),
        "gemini": GeminiClient(),
    }
