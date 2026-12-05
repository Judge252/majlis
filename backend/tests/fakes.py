"""Shared seam fakes (one copy — ticket 16 prefactor).

FakeStorage mirrors the StorageClient protocol in memory: presigned URLs are
synthetic, objects land via ``objects.add`` (use ``put_object`` to also record
a size), no network is touched. FakeProviderClient mirrors the vault's
``get_llm_provider_clients`` seam: outcomes are keyed by the decrypted secret,
so a test can make one key fail and another succeed without any network call.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Literal

from app.core.llm.providers import (
    ProviderFailure,
    ProviderOp,
    ProviderResult,
    ProviderSegment,
)
from app.models.llm_key import LlmCallOutcome


class FakeStorage:
    def __init__(self) -> None:
        self.objects: set[str] = set()
        self.sizes: dict[str, int] = {}
        self.blobs: dict[str, bytes] = {}
        self._counter = 0
        self.last_get: dict | None = None

    def put_object(self, key: str, size: int = 0, data: bytes = b"") -> None:
        self.objects.add(key)
        self.sizes[key] = size
        self.blobs[key] = data

    async def download_to_file(self, key: str, dest: Path) -> None:
        if key not in self.objects:
            raise FileNotFoundError(key)
        dest.write_bytes(self.blobs.get(key, b""))

    async def presign_put(self, key: str, content_type: str, expires_in: int) -> dict:
        self._counter += 1
        return {
            "upload_url": f"https://fake-r2/{key}?sig=put-{self._counter}",
            "object_key": key,
            "expires_in": expires_in,
        }

    async def object_exists(self, key: str) -> bool:
        return key in self.objects

    async def object_size(self, key: str) -> int | None:
        if key not in self.objects:
            return None
        return self.sizes.get(key, 0)

    async def presign_get(
        self,
        key: str,
        expires_in: int,
        filename: str | None = None,
        disposition: str | None = None,
        content_type: str | None = None,
    ) -> dict:
        self.last_get = {
            "filename": filename,
            "disposition": disposition,
            "content_type": content_type,
        }
        disp = disposition or "inline"
        safe = (filename or key.rsplit("/", 1)[-1]).replace('"', "")
        return {
            "playback_url": f"https://fake-r2/{key}?sig=get&disp={disp}&file={safe}",
            "expires_in": expires_in,
        }


class FakeTranscriptionQueue:
    """Queue seam fake: records (lesson_id, job_id), never touches Redis."""

    def __init__(self) -> None:
        self.jobs: list[tuple[str, str]] = []

    async def enqueue(self, lesson_id: str, job_id: str) -> None:
        self.jobs.append((lesson_id, job_id))


class FakeCaptionsCache:
    """In-memory caption cache with the same versioned-key contract."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.data.get(key)

    async def set(self, key: str, value: str, ttl: int) -> None:
        self.data[key] = value

    async def delete(self, key: str) -> None:
        self.data.pop(key, None)


class FakeProviderClient:
    """Provider seam fake: no network, deterministic per-key outcomes."""

    op_kind: Literal["chat", "embed"] = "chat"

    def __init__(
        self,
        outcomes: dict[str, LlmCallOutcome] | None = None,
        default: LlmCallOutcome = LlmCallOutcome.success,
        handler: Callable[[ProviderOp, str], ProviderResult] | None = None,
    ) -> None:
        self.outcomes = outcomes or {}
        self.default = default
        self.handler = handler
        self.seen: list[tuple[str, str]] = []  # (model, plaintext key)
        self.ops: list[ProviderOp] = []

    async def call(self, op: ProviderOp, api_key: str) -> ProviderResult:
        model = op.model
        self.ops.append(op)
        self.seen.append((model, api_key))
        outcome = self.outcomes.get(api_key, self.default)
        if outcome != LlmCallOutcome.success:
            raise ProviderFailure(outcome, f"provider rejected key ending {api_key[-4:]}")
        if self.handler is not None:
            return self.handler(op, api_key)
        if op.kind == "transcribe":
            return ProviderResult(
                text="نص",
                segments=(ProviderSegment(0.0, 1.0, "نص"),),
                duration=1.0,
            )
        return ProviderResult(tokens_in=4, tokens_out=2, text=op.text)
