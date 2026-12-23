"""Knowledge-base presenter: grounded RAG queries and document management."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Protocol

from src.container import Container
from src.core.context import request_id_var
from src.core.errors import AppError, Forbidden, NotFound, ValidationFailed
from src.policies.pdp import Resource
from src.rag.types import DocumentMeta
from src.schemas.views import RagQueryRequest
from src.security.audit import AuditEvent
from src.security.auth import Principal, authorize

DOC_TYPES = frozenset(
    {"filing", "statement", "research", "news", "policy", "regulation", "internal"}
)
CLASSIFICATIONS = frozenset({"public", "internal", "restricted", "confidential"})
SIGNED_URL_SECONDS = 60

READ_CHUNK = 1024 * 1024


class _Readable(Protocol):
    async def read(self, size: int = -1) -> bytes: ...


async def read_capped(file: _Readable, max_bytes: int) -> bytes:
    """Read at most ``max_bytes`` (+1 to detect overflow): an oversized upload is refused without
    holding it all in memory."""
    parts: list[bytes] = []
    total = 0
    while chunk := await file.read(READ_CHUNK):
        total += len(chunk)
        if total > max_bytes:
            raise ValidationFailed(f"file is larger than {max_bytes // (1024 * 1024)} MB")
        parts.append(chunk)
    return b"".join(parts)


class KnowledgePresenter:
    def __init__(self, container: Container) -> None:
        self.container = container

    async def query(self, principal: Principal, body: RagQueryRequest) -> dict[str, Any]:
        kb = self.container.knowledge
        doc_types = tuple(t for t in body.doc_types if t in DOC_TYPES)
        filters = kb.filters(principal.role, doc_types=doc_types, ticker=body.ticker)
        if body.search_only:
            result = await kb.search(body.question, filters, k=body.k)
            return {"question": body.question} | result.as_dict()
        return await kb.ask(body.question, filters, k=body.k)

    async def documents(self, principal: Principal) -> list[dict[str, Any]]:
        allowed = self.container.knowledge.filters(principal.role).classifications
        return [
            {
                "documentId": d.id,
                "source": d.source,
                "title": d.title,
                "docType": d.doc_type,
                "classification": d.classification,
                "status": d.status,
                "chunks": d.chunk_count,
                "updatedAt": d.updated_at,
            }
            for d in await self.container.knowledge.repo.list_documents()
            if d.classification in allowed
        ]

    async def upload(
        self,
        principal: Principal,
        name: str,
        data: bytes,
        *,
        doc_type: str,
        classification: str,
        ticker: str | None,
        fiscal_period: str | None,
        effective_date: date | None,
    ) -> dict[str, Any]:
        if doc_type not in DOC_TYPES:
            raise ValidationFailed(f"docType must be one of {sorted(DOC_TYPES)}")
        if classification not in CLASSIFICATIONS:
            raise ValidationFailed(f"classification must be one of {sorted(CLASSIFICATIONS)}")
        # ABAC (ADR-044): nobody may assign a classification they are not cleared to read.
        await authorize(
            self.container,
            principal,
            "documents:write",
            Resource("document", None, principal.tenant_id, {"classification": classification}),
        )
        meta = DocumentMeta(
            doc_type=doc_type,
            classification=classification,
            ticker=ticker.upper() if ticker else None,
            fiscal_period=fiscal_period,
            effective_date=effective_date,
        )
        try:
            uploader: uuid.UUID | None = uuid.UUID(principal.user_id)
        except ValueError:
            uploader = None
        # Validate → scan → store privately → queue (ADR-046); the worker parses and embeds.
        result = await self.container.intake.submit(
            name, data, meta, uploaded_by=uploader, correlation_id=request_id_var.get()
        )
        await self._audit(principal, "document.upload", result["status"], result["source"])
        return result | {"chunks": 0, "embedded": 0, "error": None, "warnings": []}

    async def _cleared(self, principal: Principal, document_id: str, action: str) -> str:
        """The document's classification, after checking the caller is cleared for it. A
        document above the caller's clearance answers like a missing one (no existence leak)."""
        classification = await self.container.knowledge.repo.document_classification(document_id)
        if classification is None:  # unknown, malformed or another tenant's id
            raise NotFound("document not found")
        try:
            await authorize(
                self.container,
                principal,
                action,
                Resource(
                    "document", document_id, principal.tenant_id, {"classification": classification}
                ),
            )
        except Forbidden:
            if action == "dashboard:read":
                raise NotFound("document not found") from None
            raise
        return classification

    async def status(self, principal: Principal, document_id: str) -> dict[str, Any]:
        await self._cleared(principal, document_id, "dashboard:read")
        return await self.container.document_repo.status(document_id)

    async def download(self, principal: Principal, document_id: str) -> dict[str, Any]:
        """A short-lived signed URL for the current version's source file (MT-6)."""
        await self._cleared(principal, document_id, "dashboard:read")
        repo = self.container.document_repo
        _, _, version = await repo.document_meta(document_id)
        record = await repo.version(document_id, version)
        url = await self.container.require_store().signed_url(
            record.storage_path, SIGNED_URL_SECONDS
        )
        await self._audit(principal, "document.download", "allow", document_id)
        return {"documentId": document_id, "url": url, "expiresIn": SIGNED_URL_SECONDS}

    async def delete(self, principal: Principal, document_id: str) -> dict[str, Any]:
        # ABAC: deleting needs the clearance the document's classification requires.
        await self._cleared(principal, document_id, "documents:write")
        repo = self.container.document_repo
        source = (await repo.status(document_id))["source"]
        paths = await repo.storage_paths(document_id)
        await repo.delete(document_id)  # document, versions, chunks and jobs (cascade)
        objects_deleted = True
        if paths and self.container.object_store is not None:
            try:
                await self.container.object_store.delete(paths)
            except AppError:
                objects_deleted = False  # reported and audited; the rows are already gone
        s = self.container.settings
        model = f"{s.embedding_provider}:{s.embedding_model}"
        await self.container.knowledge.repo.bump_version(model, s.embedding_dimensions)
        await self._audit(
            principal, "document.delete", "allow" if objects_deleted else "partial", source
        )
        return {"documentId": document_id, "source": source, "deleted": True,
                "objectsDeleted": objects_deleted}  # fmt: skip

    async def _audit(self, principal: Principal, action: str, decision: str, source: str) -> None:
        await self.container.audit.record(
            AuditEvent(
                action=action,
                decision=decision[:20],
                resource=f"document:{source}"[:120],
                user_id=principal.user_id,
                user_role=principal.role.value,
            )
        )
