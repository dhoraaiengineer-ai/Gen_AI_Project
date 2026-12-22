"""Document upload/delete enforce classification clearance before any work (ADR-044).

Before Phase 6 any role with ``documents:write`` could delete a confidential document it was not
allowed to read, and upload documents with a classification it could not read back.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from src.core.domain import Role
from src.core.errors import Forbidden, NotFound
from src.policies.pdp import EmbeddedPdp
from src.presenters.knowledge import KnowledgePresenter
from src.security.audit import AuditService, InMemoryAuditStore
from src.security.auth import Principal
from src.security.rbac import load_policy_data

NW = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01"


class FakeRepo:
    def __init__(self, classification: str | None) -> None:
        self.classification, self.deleted = classification, []

    async def document_classification(self, document_id: str) -> str | None:
        return self.classification

    async def delete_document(self, document_id: str) -> str:
        self.deleted.append(document_id)
        return "doc.pdf"

    async def bump_version(self, model: str, dims: int) -> None:
        return None


class FakeIngestion:
    def __init__(self) -> None:
        self.calls = 0

    async def ingest_bytes(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return SimpleNamespace(
            source="doc.pdf", status="ingested", document_id="d-1", chunks=1, embedded=1,
            error=None, warnings=[],
        )  # fmt: skip


def _presenter(classification: str | None = "confidential") -> tuple[KnowledgePresenter, Any]:
    store = InMemoryAuditStore()
    repo, ingestion = FakeRepo(classification), FakeIngestion()
    container = SimpleNamespace(
        pdp=EmbeddedPdp(load_policy_data()),
        audit=AuditService(store),
        knowledge=SimpleNamespace(repo=repo, ingestion=ingestion),
        settings=SimpleNamespace(
            embedding_provider="hash", embedding_model="m", embedding_dimensions=8
        ),
    )
    return KnowledgePresenter(container), SimpleNamespace(
        repo=repo, ingestion=ingestion, audit=store
    )  # type: ignore[arg-type]


def _who(role: Role) -> Principal:
    return Principal(user_id="00000000-0000-0000-0000-000000000001", email=None, role=role,
                     tenant_id=NW)  # fmt: skip


async def _upload(presenter: KnowledgePresenter, role: Role, classification: str) -> Any:
    return await presenter.upload(
        _who(role), "doc.pdf", b"%PDF-1.7 data", doc_type="internal",
        classification=classification, ticker=None, fiscal_period=None, effective_date=None,
    )  # fmt: skip


async def test_analyst_cannot_delete_a_confidential_document() -> None:
    presenter, fakes = _presenter("confidential")
    with pytest.raises(Forbidden, match="requires documents:read_restricted"):
        await presenter.delete(_who(Role.ANALYST), "d-1")
    assert fakes.repo.deleted == []  # nothing deleted
    assert fakes.audit.events[-1].action == "policy.decision"


async def test_cleared_role_can_delete_it() -> None:
    presenter, fakes = _presenter("confidential")
    assert (await presenter.delete(_who(Role.COMPLIANCE_OFFICER), "d-1"))["deleted"] is True
    assert fakes.repo.deleted == ["d-1"]


async def test_unknown_or_foreign_document_is_not_found() -> None:
    presenter, _ = _presenter(None)
    with pytest.raises(NotFound):
        await presenter.delete(_who(Role.COMPLIANCE_OFFICER), "d-404")


async def test_analyst_cannot_upload_with_a_classification_they_cannot_read() -> None:
    presenter, fakes = _presenter()
    with pytest.raises(Forbidden):
        await _upload(presenter, Role.ANALYST, "confidential")
    assert fakes.ingestion.calls == 0  # rejected before any ingestion work


async def test_analyst_can_upload_internal_documents() -> None:
    presenter, fakes = _presenter()
    assert (await _upload(presenter, Role.ANALYST, "internal"))["status"] == "ingested"
    assert fakes.ingestion.calls == 1
