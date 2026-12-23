"""Document upload/delete/read enforce classification clearance before any work (ADR-044/046).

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
        self.classification = classification

    async def document_classification(self, document_id: str) -> str | None:
        return self.classification

    async def bump_version(self, model: str, dims: int) -> None:
        return None


class FakeDocuments:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def status(self, document_id: str) -> dict[str, Any]:
        return {"documentId": document_id, "source": "doc.pdf", "status": "ready"}

    async def storage_paths(self, document_id: str) -> list[str]:
        return [f"tenant/{NW}/documents/{document_id}/1/source"]

    async def delete(self, document_id: str) -> None:
        self.deleted.append(document_id)


class FakeStore:
    def __init__(self) -> None:
        self.deleted: list[str] = []

    async def delete(self, paths: list[str]) -> None:
        self.deleted.extend(paths)


class FakeIntake:
    def __init__(self) -> None:
        self.calls = 0

    async def submit(self, name: str, data: bytes, meta: Any, **kwargs: Any) -> dict[str, Any]:
        self.calls += 1
        return {"source": name, "status": "queued", "documentId": "d-1", "jobId": "j-1"}


def _presenter(classification: str | None = "confidential") -> tuple[KnowledgePresenter, Any]:
    store = InMemoryAuditStore()
    repo, intake, documents, objects = (
        FakeRepo(classification),
        FakeIntake(),
        FakeDocuments(),
        FakeStore(),
    )
    container = SimpleNamespace(
        pdp=EmbeddedPdp(load_policy_data()),
        audit=AuditService(store),
        knowledge=SimpleNamespace(repo=repo),
        intake=intake,
        document_repo=documents,
        object_store=objects,
        settings=SimpleNamespace(
            embedding_provider="hash", embedding_model="m", embedding_dimensions=8
        ),
    )
    return KnowledgePresenter(container), SimpleNamespace(  # type: ignore[arg-type]
        intake=intake, documents=documents, objects=objects, audit=store
    )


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
    assert fakes.documents.deleted == [] and fakes.objects.deleted == []  # nothing deleted
    assert fakes.audit.events[-1].action == "policy.decision"


async def test_cleared_role_can_delete_it() -> None:
    presenter, fakes = _presenter("confidential")
    result = await presenter.delete(_who(Role.COMPLIANCE_OFFICER), "d-1")
    assert result["deleted"] is True and result["objectsDeleted"] is True
    assert fakes.documents.deleted == ["d-1"] and len(fakes.objects.deleted) == 1


async def test_unknown_or_foreign_document_is_not_found() -> None:
    presenter, _ = _presenter(None)
    with pytest.raises(NotFound):
        await presenter.delete(_who(Role.COMPLIANCE_OFFICER), "d-404")


async def test_analyst_cannot_upload_with_a_classification_they_cannot_read() -> None:
    presenter, fakes = _presenter()
    with pytest.raises(Forbidden):
        await _upload(presenter, Role.ANALYST, "confidential")
    assert fakes.intake.calls == 0  # rejected before anything is stored


async def test_analyst_can_upload_internal_documents() -> None:
    presenter, fakes = _presenter()
    assert (await _upload(presenter, Role.ANALYST, "internal"))["status"] == "queued"
    assert fakes.intake.calls == 1


async def test_document_above_clearance_reads_as_missing() -> None:
    presenter, _ = _presenter("confidential")
    with pytest.raises(NotFound):  # no existence leak through status or download
        await presenter.status(_who(Role.ANALYST), "d-1")
    with pytest.raises(NotFound):
        await presenter.download(_who(Role.ANALYST), "d-1")
