"""Ticket 01: provider adapters never touch the network in unit tests.

The seam is the provider client: it receives an operation and a decrypted key
and returns token counts, or a classified failure whose diagnostic has the
key redacted from body, headers and URL before it can reach the usage log.
"""

import httpx
import pytest

from app.core.llm.providers import (
    GeminiClient,
    OpenAiCompatibleClient,
    ProviderFailure,
    ProviderOp,
    ProviderPayloadTooLarge,
    ProviderSegment,
    UnsupportedOperation,
    redact,
)
from app.models.llm_key import LlmCallOutcome


def _json_response(data: object, status: int = 200) -> httpx.Response:
    return httpx.Response(status, json=data, request=httpx.Request("POST", "https://provider.test"))


@pytest.mark.parametrize(
    ("base_url", "name", "expected_url"),
    [
        (
            "https://api.groq.com/openai/v1",
            "Groq",
            "https://api.groq.com/openai/v1/chat/completions",
        ),
        (
            "https://openrouter.ai/api/v1",
            "OpenRouter",
            "https://openrouter.ai/api/v1/chat/completions",
        ),
    ],
)
async def test_openai_compatible_probe_sends_model_and_bearer_key(
    base_url: str, name: str, expected_url: str
) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json_response({"usage": {"prompt_tokens": 7, "completion_tokens": 3}})

    client = OpenAiCompatibleClient(
        base_url=base_url, name=name, transport=httpx.MockTransport(handler)
    )

    result = await client.call(
        ProviderOp(kind="chat", model="llama-3.3-70b-versatile", text="ping"),
        "gsk_secret1234",
    )

    assert str(seen[0].url) == expected_url
    assert seen[0].headers["authorization"] == "Bearer gsk_secret1234"
    assert b"llama-3.3-70b-versatile" in seen[0].content
    assert result.tokens_in == 7
    assert result.tokens_out == 3


async def test_gemini_embed_uses_header_not_query_and_reads_no_tokens() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json_response({"embedding": {"values": [0.1]}})

    client = GeminiClient(transport=httpx.MockTransport(handler))

    result = await client.call(
        ProviderOp(kind="embed", model="text-embedding-004", text="ping"),
        "gemini_secret1234",
    )

    assert "gemini_secret1234" not in str(seen[0].url)
    assert seen[0].headers["x-goog-api-key"] == "gemini_secret1234"
    assert "text-embedding-004" in str(seen[0].url)
    assert result.tokens_in is None
    assert result.tokens_out is None


@pytest.mark.parametrize(
    ("response", "outcome"),
    [
        (_json_response({"error": "rate limit"}, 429), LlmCallOutcome.rate_limited),
        (_json_response({"error": "downstream"}, 503), LlmCallOutcome.provider_error),
        (_json_response({"error": "bad key"}, 401), LlmCallOutcome.client_error),
    ],
)
async def test_provider_http_status_is_classified(
    response: httpx.Response, outcome: LlmCallOutcome
) -> None:
    client = OpenAiCompatibleClient(
        base_url="https://api.groq.com/openai/v1",
        name="Groq",
        transport=httpx.MockTransport(lambda r: response),
    )

    with pytest.raises(ProviderFailure) as exc:
        await client.call(ProviderOp(kind="chat", model="m", text="ping"), "gsk_secret1234")

    assert exc.value.outcome == outcome


async def test_timeout_is_a_network_failure_and_diagnostic_is_redacted() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            "connect failed for gsk_secret1234 with gsk%5Fsecret1234", request=request
        )

    client = OpenAiCompatibleClient(
        base_url="https://api.groq.com/openai/v1",
        name="Groq",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(ProviderFailure) as exc:
        await client.call(ProviderOp(kind="chat", model="m", text="ping"), "gsk_secret1234")

    assert exc.value.outcome == LlmCallOutcome.network_error
    assert "gsk_secret1234" not in exc.value.diagnostic
    assert "gsk%5Fsecret1234" not in exc.value.diagnostic


async def test_groq_transcribe_posts_multipart_and_parses_verbose_segments(
    tmp_path,
) -> None:
    audio = tmp_path / "chunk.mp3"
    audio.write_bytes(b"ID3 audio bytes")
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _json_response(
            {
                "text": "نص",
                "duration": 12.5,
                "segments": [
                    {"start": 0.0, "end": 1.5, "text": " أول "},
                    {"start": 2, "end": 3.25, "text": "ثاني"},
                ],
            }
        )

    client = OpenAiCompatibleClient(
        base_url="https://api.groq.com/openai/v1",
        name="Groq",
        transport=httpx.MockTransport(handler),
        supports_transcribe=True,
    )
    result = await client.call(
        ProviderOp(
            kind="transcribe",
            model="whisper-large-v3",
            audio_path=str(audio),
            language="ar",
            timeout_sec=900,
        ),
        "gsk_secret1234",
    )

    request = seen[0]
    assert str(request.url) == "https://api.groq.com/openai/v1/audio/transcriptions"
    assert request.headers["authorization"] == "Bearer gsk_secret1234"
    body = request.content
    assert b'name="model"' in body and b"whisper-large-v3" in body
    assert b'name="response_format"' in body and b"verbose_json" in body
    assert b'name="language"' in body and b"\r\n\r\nar\r\n" in body
    assert b"ID3 audio bytes" in body
    assert result.duration == 12.5
    assert result.segments == (
        ProviderSegment(start=0.0, end=1.5, text="أول"),
        ProviderSegment(start=2.0, end=3.25, text="ثاني"),
    )


async def test_payload_too_large_is_distinct_from_a_bad_key(tmp_path) -> None:
    audio = tmp_path / "chunk.mp3"
    audio.write_bytes(b"x")
    client = OpenAiCompatibleClient(
        base_url="https://api.groq.com/openai/v1",
        name="Groq",
        transport=httpx.MockTransport(
            lambda r: _json_response({"error": "gsk_secret1234 too large"}, 413)
        ),
        supports_transcribe=True,
    )
    with pytest.raises(ProviderPayloadTooLarge) as exc:
        await client.call(
            ProviderOp(kind="transcribe", model="m", audio_path=str(audio)),
            "gsk_secret1234",
        )
    assert exc.value.outcome == LlmCallOutcome.client_error
    assert "gsk_secret1234" not in exc.value.diagnostic


async def test_unsupported_operation_is_not_a_key_failure() -> None:
    client = GeminiClient(transport=httpx.MockTransport(lambda r: _json_response({})))

    with pytest.raises(UnsupportedOperation):
        await client.call(ProviderOp(kind="chat", model="m", text="ping"), "gemini_secret1234")


def test_redact_covers_plain_url_encoded_and_truncates() -> None:
    text = "key=gsk_abc and gsk%5Fabc then " + "x" * 900

    cleaned = redact(text, "gsk_abc")

    assert "gsk_abc" not in cleaned
    assert "gsk%5Fabc" not in cleaned
    assert len(cleaned) <= 500
