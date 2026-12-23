"""Only registry-approved models are called; suspension is the model kill switch (ADR-047)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from langchain_core.embeddings import Embeddings
from pydantic import SecretStr

from src.api.main import create_app
from src.config.settings import ModelSpec, Settings
from src.container import Container
from src.core.domain import Role
from src.core.errors import Conflict, NotFound, ProviderUnavailable
from src.data.repositories.model_registry import ModelEntry, ModelRegistry
from src.providers.embeddings import GatedEmbeddings
from src.providers.llm import LlmFactory
from src.providers.reranker import CrossEncoderReranker
from src.security.auth import Principal, require_user


def _entry(
    key: str, status: str = "approved", purposes: tuple[str, ...] = ("answer",)
) -> ModelEntry:
    provider, _, model = key.partition(":")
    return ModelEntry(provider, model, "provider-managed", frozenset(purposes), "external",
                      "internal", status)  # fmt: skip


REGISTRY = ModelRegistry.static(
    [
        _entry("euri:gpt-4.1-mini", purposes=("answer", "agent")),
        _entry("gemini:gemini-3.8-flash", status="suspended"),
        _entry("groq:openai/gpt-oss-120b"),
        _entry("anthropic:claude-haiku-5-5", status="proposed", purposes=("answer", "agent")),
        _entry("old:model", status="retired"),
        _entry("local:bge", purposes=("embedding",)),
    ]
)


def _settings(**values: object) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        euri_api_key=SecretStr("k"),
        gemini_api_key=SecretStr("k"),
        groq_api_key=SecretStr("k"),
        **values,
    )


# ---------------------------------------------------------------- registry answers
def test_unloaded_registry_refuses_everything() -> None:
    assert ModelRegistry(None).denial("euri:gpt-4.1-mini", "answer") == (
        "the model registry is not loaded"
    )


@pytest.mark.parametrize(
    ("key", "purpose", "expected"),
    [
        ("euri:gpt-4.1-mini", "answer", None),
        ("euri:gpt-4.1-mini", "agent", None),
        ("euri:gpt-4.1-mini", "embedding", "not approved for embedding"),
        ("gemini:gemini-3.8-flash", "answer", "is suspended"),
        ("anthropic:claude-haiku-5-5", "answer", "is proposed"),
        ("unknown:model", "answer", "is not registered"),
    ],
)
def test_denial_reasons(key: str, purpose: str, expected: str | None) -> None:
    reason = REGISTRY.denial(key, purpose)
    assert reason is None if expected is None else (reason is not None and expected in reason)


def test_candidate_is_approved_only_in_the_evaluation_copy() -> None:
    trial = REGISTRY.with_candidate("anthropic:claude-haiku-5-5", ("answer",))
    assert trial.denial("anthropic:claude-haiku-5-5", "answer") is None
    assert REGISTRY.denial("anthropic:claude-haiku-5-5", "answer") is not None  # unchanged
    assert trial.denial("gemini:gemini-3.8-flash", "answer") is not None  # others as they were


def test_unregistered_or_retired_models_cannot_be_candidates() -> None:
    with pytest.raises(NotFound):
        REGISTRY.with_candidate("made:up", ("answer",))
    with pytest.raises(Conflict):
        REGISTRY.with_candidate("old:model", ("answer",))


# ---------------------------------------------------------------- LLM chains
def test_chains_keep_only_approved_models_in_order() -> None:
    factory = LlmFactory(_settings(), gate=REGISTRY.denial)
    chain = [
        ModelSpec.parse("gemini:gemini-3.8-flash"),
        ModelSpec.parse("euri:gpt-4.1-mini"),
        ModelSpec.parse("groq:openai/gpt-oss-120b"),
    ]
    assert [s.key for s in factory.approved(chain, "answer")] == [
        "euri:gpt-4.1-mini",
        "groq:openai/gpt-oss-120b",
    ]


def test_no_gate_or_no_approved_model_fails_closed() -> None:
    chain = [ModelSpec.parse("gemini:gemini-3.8-flash")]
    with pytest.raises(ProviderUnavailable, match="registry unavailable"):
        LlmFactory(_settings()).approved(chain, "answer")
    with pytest.raises(ProviderUnavailable, match="no approved model"):
        LlmFactory(_settings(), gate=REGISTRY.denial).approved(chain, "answer")


def test_suspending_the_primary_falls_back_without_a_restart() -> None:
    live = ModelRegistry.static([_entry("euri:gpt-4.1-mini"), _entry("groq:openai/gpt-oss-120b")])
    factory = LlmFactory(_settings(), gate=live.denial)
    chain = [ModelSpec.parse("euri:gpt-4.1-mini"), ModelSpec.parse("groq:openai/gpt-oss-120b")]
    assert factory.approved(chain, "answer")[0].key == "euri:gpt-4.1-mini"
    live._set([_entry("euri:gpt-4.1-mini", "suspended"), _entry("groq:openai/gpt-oss-120b")])
    assert [s.key for s in factory.approved(chain, "answer")] == ["groq:openai/gpt-oss-120b"]


# ---------------------------------------------------------------- embeddings and re-ranker
class _Counting(Embeddings):
    def __init__(self) -> None:
        self.calls = 0

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [[0.0] for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        self.calls += 1
        return [0.0]


async def test_unapproved_embedding_model_is_refused_before_any_work() -> None:
    inner = _Counting()
    gated = GatedEmbeddings(inner, "local:other", REGISTRY.denial)
    with pytest.raises(ProviderUnavailable, match="not registered"):
        await gated.aembed_query("q")
    with pytest.raises(ProviderUnavailable):
        gated.embed_documents(["d"])
    assert inner.calls == 0
    assert GatedEmbeddings(inner, "local:bge", REGISTRY.denial).embed_query("q") == [0.0]


async def test_unapproved_reranker_raises_so_the_chain_falls_back() -> None:
    reranker = CrossEncoderReranker("ms-marco", gate=REGISTRY.denial)
    with pytest.raises(ProviderUnavailable, match="re-ranker refused"):
        await reranker.scores("q", ["p"])
    assert reranker._model is None  # never loaded


# ---------------------------------------------------------------- governance routes
def _client(role: Role) -> TestClient:
    s = Settings(_env_file=None, redis_enabled=False)  # type: ignore[call-arg]
    app = create_app(container=Container(settings=s))
    principal = Principal(user_id="u-1", email=None, role=role,
                          tenant_id="0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01")  # fmt: skip
    app.dependency_overrides[require_user] = lambda: principal
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("role", [Role.ANALYST, Role.VIEWER, Role.RISK_MANAGER])
def test_governance_views_need_governance_read(role: Role) -> None:
    with _client(role) as client:
        assert client.get("/api/v1/governance/models").status_code == 403
        assert client.get("/api/v1/governance/evaluations").status_code == 403
