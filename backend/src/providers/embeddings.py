"""Embedding providers (bi-encoder) with retries, circuit breaker and a dimension check.

Embeddings retry up to 4 times with exponential backoff (they are idempotent and usually run in
batches during ingestion). Every vector must have the configured dimensions, because the
pgvector column is fixed at ``vector(1536)`` and embeddings from different models can't be mixed.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

from langchain_core.embeddings import Embeddings
from langchain_openai import OpenAIEmbeddings

from src.config.settings import Settings
from src.core.errors import AppError, ProviderError, ProviderUnavailable, map_provider_exception
from src.core.metrics import EMBEDDING_LATENCY, EMBEDDING_REQUESTS
from src.core.retry import retry_async, retry_sync
from src.providers.llm import BREAKERS
from src.rag.embeddings import HashEmbeddings

logger = logging.getLogger(__name__)

EMBEDDING_ATTEMPTS = 4


class ResilientOpenAIEmbeddings(OpenAIEmbeddings):
    resilience_key: str = ""
    provider_name: str = "openai"
    expected_dimensions: int = 1536

    def _check(self, vectors: list[list[float]]) -> list[list[float]]:
        bad = {len(v) for v in vectors if len(v) != self.expected_dimensions}
        if bad:
            raise ProviderError(
                "embedding dimension mismatch",
                details={
                    "model": self.resilience_key,
                    "expected": self.expected_dimensions,
                    "got": sorted(bad),
                },
            )
        return vectors

    def _fail(self, exc: BaseException, started: float) -> AppError:
        error = map_provider_exception(exc, provider=self.provider_name)
        BREAKERS.get(self.resilience_key).record_failure(error)
        EMBEDDING_REQUESTS.labels(model=self.resilience_key, status=error.code).inc()
        EMBEDDING_LATENCY.labels(model=self.resilience_key).observe(time.perf_counter() - started)
        return error

    def _ok(self, started: float, count: int) -> None:
        BREAKERS.get(self.resilience_key).record_success()
        EMBEDDING_REQUESTS.labels(model=self.resilience_key, status="ok").inc()
        EMBEDDING_LATENCY.labels(model=self.resilience_key).observe(time.perf_counter() - started)
        logger.debug("embedded", extra={"model": self.resilience_key, "count": count})

    def embed_documents(
        self, texts: list[str], chunk_size: int | None = None, **kwargs: Any
    ) -> list[list[float]]:
        def once() -> list[list[float]]:
            BREAKERS.get(self.resilience_key).before_call()
            started = time.perf_counter()
            try:
                vectors = super(ResilientOpenAIEmbeddings, self).embed_documents(
                    texts, chunk_size=chunk_size, **kwargs
                )
            except Exception as exc:
                raise self._fail(exc, started) from exc
            self._ok(started, len(texts))
            return self._check(vectors)

        return retry_sync(once, attempts=EMBEDDING_ATTEMPTS, label=self.resilience_key)

    async def aembed_documents(
        self, texts: list[str], chunk_size: int | None = None, **kwargs: Any
    ) -> list[list[float]]:
        async def once() -> list[list[float]]:
            BREAKERS.get(self.resilience_key).before_call()
            started = time.perf_counter()
            try:
                vectors = await super(ResilientOpenAIEmbeddings, self).aembed_documents(
                    texts, chunk_size=chunk_size, **kwargs
                )
            except Exception as exc:
                raise self._fail(exc, started) from exc
            self._ok(started, len(texts))
            return self._check(vectors)

        return await retry_async(once, attempts=EMBEDDING_ATTEMPTS, label=self.resilience_key)

    def embed_query(self, text: str, **kwargs: Any) -> list[float]:
        return self.embed_documents([text], **kwargs)[0]

    async def aembed_query(self, text: str, **kwargs: Any) -> list[float]:
        return (await self.aembed_documents([text], **kwargs))[0]


BGE_QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "


class LocalEmbeddings(Embeddings):
    """A sentence-transformers bi-encoder running in this process (owner decision D5, ADR-046):
    document text never leaves the machine to be embedded. Vectors are L2-normalised (cosine).
    The model loads on first use; calls run in a worker thread so the event loop stays free."""

    def __init__(self, model: str, dimensions: int, *, query_instruction: str = "") -> None:
        self.model_name, self.dimensions, self.query_instruction = (
            model,
            dimensions,
            query_instruction,
        )
        self._model: Any = None

    def _encoder(self) -> Any:
        if self._model is None:
            from sentence_transformers import SentenceTransformer  # noqa: PLC0415 - heavy

            self._model = SentenceTransformer(self.model_name, device="cpu")
        return self._model

    def _encode(self, texts: list[str]) -> list[list[float]]:
        started = time.perf_counter()
        key = f"local:{self.model_name}"
        vectors = self._encoder().encode(texts, normalize_embeddings=True, batch_size=32)
        result = [list(map(float, v)) for v in vectors]
        bad = {len(v) for v in result if len(v) != self.dimensions}
        if bad:
            raise ProviderError(
                "embedding dimension mismatch",
                details={"model": key, "expected": self.dimensions, "got": sorted(bad)},
            )
        EMBEDDING_REQUESTS.labels(model=key, status="ok").inc()
        EMBEDDING_LATENCY.labels(model=key).observe(time.perf_counter() - started)
        return result

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._encode([self.query_instruction + text])[0]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return await asyncio.to_thread(self._encode, texts)

    async def aembed_query(self, text: str) -> list[float]:
        return (await asyncio.to_thread(self._encode, [self.query_instruction + text]))[0]


class GatedEmbeddings(Embeddings):
    """Checks the model registry before every call (ADR-047): a suspended or unapproved
    embedding model is refused at once, with no vector computed or text sent anywhere."""

    def __init__(self, inner: Embeddings, key: str, gate: Callable[[str, str], str | None]) -> None:
        self.inner, self.key, self.gate = inner, key, gate

    def _check(self) -> None:
        reason = self.gate(self.key, "embedding")
        if reason is not None:
            raise ProviderUnavailable(f"embeddings refused: {reason}")

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self._check()
        return self.inner.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        self._check()
        return self.inner.embed_query(text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        self._check()
        return await self.inner.aembed_documents(texts)

    async def aembed_query(self, text: str) -> list[float]:
        self._check()
        return await self.inner.aembed_query(text)


def build_embeddings(settings: Settings) -> Embeddings:
    """Embeddings for ``EMBEDDING_PROVIDER``/``EMBEDDING_MODEL``."""
    provider, model = settings.embedding_provider, settings.embedding_model
    if provider == "hash":
        if settings.app_env != "test":
            raise ProviderError("the hash embedder is for tests only; set EMBEDDING_PROVIDER")
        return HashEmbeddings(dimensions=settings.embedding_dimensions)
    if provider == "local":
        instruction = BGE_QUERY_INSTRUCTION if "bge" in model.lower() else ""
        return LocalEmbeddings(model, settings.embedding_dimensions, query_instruction=instruction)
    endpoints = {
        "euri": (settings.euri_base_url, settings.euri_api_key),
        "gemini": (settings.gemini_base_url, settings.gemini_api_key),
        "openai": (None, settings.openai_api_key),
    }
    if provider not in endpoints:
        raise ProviderError(f"embedding provider {provider!r} is not supported")
    base_url, key = endpoints[provider]
    if key is None:
        raise ProviderUnavailable(f"{provider} has no API key for embeddings")
    kwargs: dict[str, Any] = {
        "model": model,
        "api_key": key,
        "max_retries": 0,
        "timeout": settings.llm_timeout_seconds,
        "check_embedding_ctx_length": False,
        "chunk_size": 256,
        "resilience_key": f"{provider}:{model}",
        "provider_name": provider,
        "expected_dimensions": settings.embedding_dimensions,
    }
    if base_url:
        kwargs["base_url"] = base_url
    return ResilientOpenAIEmbeddings(**kwargs)
