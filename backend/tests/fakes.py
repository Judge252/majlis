"""Shared seam fakes (one copy — ticket 16 prefactor).

FakeStorage mirrors the StorageClient protocol in memory: presigned URLs are
synthetic, objects land via ``objects.add`` (use ``put_object`` to also record
a size), no network is touched. FakeProviderClient mirrors the vault's
``get_llm_provider_clients`` seam: outcomes are keyed by the decrypted secret,
so a test can make one key fail and another succeed without any network call.
"""

from typing import Literal

from app.core.llm.providers import ProviderFailure, ProviderOp, ProviderResult
from app.models.llm_key import LlmCallOutcome


class FakeStorage:
    def __init__(self) -> None:
        self.objects: set[str] = set()
        self.sizes: dict[str, int] = {}
        self._counter = 0
        self.last_get: dict | None = None

    def put_object(self, key: str, size: int = 0) -> None:
        self.objects.add(key)
        self.sizes[key] = size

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


class FakeProviderClient:
    """Provider seam fake: no network, deterministic per-key outcomes."""

    op_kind: Literal["chat", "embed"] = "chat"

    def __init__(
        self,
        outcomes: dict[str, LlmCallOutcome] | None = None,
        default: LlmCallOutcome = LlmCallOutcome.success,
    ) -> None:
        self.outcomes = outcomes or {}
        self.default = default
        self.seen: list[tuple[str, str]] = []  # (model, plaintext key)
        self.ops: list[ProviderOp] = []

    async def call(self, op: ProviderOp, api_key: str) -> ProviderResult:
        model = op.model
        self.ops.append(op)
        self.seen.append((model, api_key))
        outcome = self.outcomes.get(api_key, self.default)
        if outcome != LlmCallOutcome.success:
            raise ProviderFailure(outcome, f"provider rejected key ending {api_key[-4:]}")
        return ProviderResult(tokens_in=4, tokens_out=2)
