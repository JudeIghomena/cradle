"""Embeddings behind one small interface (Architecture.md section 5.3).

Voyage is used in staging and production: passages are embedded in document mode and questions in query
mode. The OpenAI adapter exists only for the comparison eval. Both call the providers' REST APIs with
httpx, batch inputs, and retry rate limits and server errors with backoff; other errors fail at once.
"""

import random
import time
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import Any, Protocol

import httpx

from cradle.core.config import get_settings
from cradle.models import EMBED_DIMENSIONS

RETRYABLE = frozenset({429, 500, 502, 503, 504})
MAX_ATTEMPTS = 5


class EmbeddingError(RuntimeError):
    """Raised when a provider refuses or keeps failing. Never carries the API key or input text."""


class Embedder(Protocol):
    model: str

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


def batches(texts: Sequence[str], max_items: int, max_chars: int) -> list[list[str]]:
    """Groups that stay under the provider's per request count and size, keeping order."""
    groups: list[list[str]] = []
    current: list[str] = []
    size = 0
    for text in texts:
        if current and (len(current) >= max_items or size + len(text) > max_chars):
            groups.append(current)
            current, size = [], 0
        current.append(text)
        size += len(text)
    if current:
        groups.append(current)
    return groups


class _HttpEmbedder:
    url: str
    model: str
    max_items: int
    max_chars: int

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.model = model
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=httpx.Timeout(60, connect=10),
            transport=transport,
        )
        self._sleep = sleep

    def _payload(self, texts: list[str], mode: str) -> dict[str, Any]:
        raise NotImplementedError

    def _post(self, payload: dict[str, Any]) -> list[list[float]]:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._client.post(self.url, json=payload)
            except httpx.TransportError as exc:
                if attempt == MAX_ATTEMPTS:
                    raise EmbeddingError(f"{type(self).__name__}: connection failed") from exc
            else:
                if response.status_code == 200:
                    rows = sorted(response.json()["data"], key=lambda row: row["index"])
                    vectors = [row["embedding"] for row in rows]
                    if len(vectors) != len(payload["input"]) or any(
                        len(v) != EMBED_DIMENSIONS for v in vectors
                    ):
                        raise EmbeddingError(f"{type(self).__name__}: unexpected response shape")
                    return vectors
                if response.status_code not in RETRYABLE or attempt == MAX_ATTEMPTS:
                    raise EmbeddingError(f"{type(self).__name__}: HTTP {response.status_code}")
            # Exponential backoff with jitter, as the providers recommend.
            self._sleep(min(30.0, 2**attempt) * random.uniform(0.5, 1.0))  # noqa: S311 (not security)
        raise AssertionError("unreachable")

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for group in batches(texts, self.max_items, self.max_chars):
            vectors.extend(self._post(self._payload(group, "document")))
        return vectors

    def embed_query(self, text: str) -> list[float]:
        return self._post(self._payload([text], "query"))[0]


class VoyageEmbedder(_HttpEmbedder):
    url = "https://api.voyageai.com/v1/embeddings"
    max_items = 128
    max_chars = 400_000  # about 100K tokens, well under voyage-4's 320K per request

    def _payload(self, texts: list[str], mode: str) -> dict[str, Any]:
        return {"input": texts, "model": self.model, "input_type": mode, "output_dimension": EMBED_DIMENSIONS}


class OpenAIEmbedder(_HttpEmbedder):
    """Comparison eval only. OpenAI has no query or document mode."""

    url = "https://api.openai.com/v1/embeddings"
    max_items = 256
    max_chars = 400_000

    def _payload(self, texts: list[str], mode: str) -> dict[str, Any]:
        return {"input": texts, "model": self.model, "dimensions": EMBED_DIMENSIONS}


@lru_cache
def get_embedder() -> Embedder | None:
    """The production embedder for EMBED_MODEL, or None until VOYAGE_API_KEY is set."""
    return embedder_for_model(get_settings().embed_model)


@lru_cache
def embedder_for_model(model: str) -> Embedder | None:
    """A Voyage embedder for a given model: the live index model can differ from EMBED_MODEL until a
    rebuild swaps it (embeddings/live.py). None until VOYAGE_API_KEY is set."""
    settings = get_settings()
    if settings.voyage_api_key is None:
        return None
    return VoyageEmbedder(settings.voyage_api_key.get_secret_value(), model)


def passage_text(section: str | None, heading: str | None, text: str) -> str:
    """What gets embedded: the section and heading give a short passage its context."""
    label = " ".join(part for part in (f"Section {section}" if section else None, heading) if part)
    return f"{label}\n{text}" if label else text
