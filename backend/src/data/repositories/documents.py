"""Document uploads, versions and the durable ingestion queue (ADR-046, MT-6, MT-8).

Tenant-scoped through the ORM hook and RLS; the only cross-tenant path is
``claim_next_job``, which calls the narrowly scoped ``claim_ingestion_job`` database function.
Object paths are derived from ids here and nowhere else.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text, update

from src.core.errors import NotFound
from src.core.tenancy import require_tenant
from src.db.models import Document, DocumentVersion, IngestionJob
from src.db.session import Database
from src.rag.types import DocumentMeta

ACTIVE_STATUSES = ("queued", "processing", "ready")


def object_path(tenant_id: uuid.UUID | str, document_id: uuid.UUID | str, version: int) -> str:
    return f"tenant/{tenant_id}/documents/{document_id}/{int(version)}/source"


@dataclass(frozen=True)
class UploadPlan:
    document_id: uuid.UUID
    version: int
    storage_path: str
    unchanged: bool  # same bytes as the current, healthy version


@dataclass(frozen=True)
class ClaimedJob:
    job_id: str
    tenant_id: str
    document_id: str
    version: int
    initiated_by: str | None
    attempts: int
    max_attempts: int
    correlation_id: str | None


@dataclass(frozen=True)
class VersionRecord:
    storage_path: str
    sha256: str
    mime_type: str
    size_bytes: int


class DocumentRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------------ intake
    async def plan_upload(self, source: str, sha256: str) -> UploadPlan:
        tenant = require_tenant()
        async with self.db.sessions() as session:
            row = await session.scalar(select(Document).where(Document.source == source))
        if row is None:
            document_id = uuid.uuid4()
            return UploadPlan(document_id, 1, object_path(tenant, document_id, 1), False)
        unchanged = row.sha256 == sha256 and row.status in ACTIVE_STATUSES
        version = row.current_version if unchanged else row.current_version + 1
        return UploadPlan(row.id, version, object_path(tenant, row.id, version), unchanged)

    async def record_upload(
        self,
        plan: UploadPlan,
        *,
        source: str,
        meta: DocumentMeta,
        sha256: str,
        size_bytes: int,
        mime_type: str,
        scan_status: str,
        uploaded_by: uuid.UUID | None,
        embedding_model: str,
        correlation_id: str | None,
    ) -> str:
        """Create/update the document, append the version and queue its ingestion (one
        transaction). Returns the job id."""
        values: dict[str, Any] = {
            "title": (meta.title or source)[:300],
            "doc_type": meta.doc_type,
            "ticker": meta.ticker,
            "fiscal_period": meta.fiscal_period,
            "classification": meta.classification,
            "effective_date": meta.effective_date,
            "expiry_date": meta.expiry_date,
            "status": "queued",
            "error": None,
            "current_version": plan.version,
            "storage_path": plan.storage_path,
            "mime_type": mime_type,
            "size_bytes": size_bytes,
            "sha256": sha256,
            "scan_status": scan_status,
            "uploaded_by": uploaded_by,
            "embedding_model": embedding_model,
        }
        job_id = uuid.uuid4()
        async with self.db.session() as session:
            existing = await session.get(Document, plan.document_id)
            if existing is None:
                session.add(
                    Document(
                        id=plan.document_id,
                        source=source,
                        source_type=source.rsplit(".", 1)[-1].lower()[:20],
                        content_hash="-",
                        **values,
                    )
                )
            else:
                for key, value in values.items():
                    setattr(existing, key, value)
            await session.flush()
            session.add(
                DocumentVersion(
                    document_id=plan.document_id,
                    version=plan.version,
                    storage_path=plan.storage_path,
                    sha256=sha256,
                    size_bytes=size_bytes,
                    mime_type=mime_type,
                    uploaded_by=uploaded_by,
                )
            )
            session.add(
                IngestionJob(
                    id=job_id,
                    document_id=plan.document_id,
                    version=plan.version,
                    initiated_by=uploaded_by,
                    correlation_id=(correlation_id or None) and correlation_id[:64],
                )
            )
        return str(job_id)

    # ------------------------------------------------------------------ worker
    async def claim_next_job(self, worker: str, per_tenant: int) -> ClaimedJob | None:
        """Cross-tenant claim through the narrowly scoped database function."""
        async with self.db.session() as session:
            row = (
                await session.execute(
                    text("SELECT * FROM public.claim_ingestion_job(:worker, :per_tenant)"),
                    {"worker": worker, "per_tenant": per_tenant},
                )
            ).first()
        if row is None:
            return None
        return ClaimedJob(
            job_id=str(row.job_id),
            tenant_id=str(row.tenant_id),
            document_id=str(row.document_id),
            version=int(row.version),
            initiated_by=str(row.initiated_by) if row.initiated_by else None,
            attempts=int(row.attempts),
            max_attempts=int(row.max_attempts),
            correlation_id=row.correlation_id,
        )

    async def version_exists(self, document_id: str, version: int) -> bool:
        async with self.db.sessions() as session:
            found = await session.scalar(
                select(DocumentVersion.id).where(
                    DocumentVersion.document_id == uuid.UUID(document_id),
                    DocumentVersion.version == version,
                )
            )
        return found is not None

    async def version(self, document_id: str, version: int) -> VersionRecord:
        async with self.db.sessions() as session:
            row = await session.scalar(
                select(DocumentVersion).where(
                    DocumentVersion.document_id == uuid.UUID(document_id),
                    DocumentVersion.version == version,
                )
            )
        if row is None:
            raise NotFound("document version not found")
        return VersionRecord(row.storage_path, row.sha256, row.mime_type, row.size_bytes)

    async def document_meta(self, document_id: str) -> tuple[str, DocumentMeta, int]:
        """(source, meta, current version) of one of the current tenant's documents."""
        async with self.db.sessions() as session:
            row = await session.get(Document, uuid.UUID(document_id))
        if row is None:
            raise NotFound("document not found")
        meta = DocumentMeta(
            doc_type=row.doc_type,
            classification=row.classification,
            ticker=row.ticker,
            fiscal_period=row.fiscal_period,
            effective_date=row.effective_date,
            expiry_date=row.expiry_date,
            title=row.title,
        )
        return row.source, meta, row.current_version

    async def set_document_state(
        self,
        document_id: str,
        *,
        status: str,
        error: str | None = None,
        pii_kinds: list[str] | None = None,
        scan_status: str | None = None,
    ) -> None:
        values: dict[str, Any] = {"status": status, "error": (error or None) and error[:500]}
        if pii_kinds is not None:
            values["pii_kinds"] = sorted(set(pii_kinds))
        if scan_status is not None:
            values["scan_status"] = scan_status
        async with self.db.session() as session:
            await session.execute(
                update(Document).where(Document.id == uuid.UUID(document_id)).values(**values)
            )

    async def finish_job(
        self, job_id: str, *, status: str, error: str | None = None, retry_in: float | None = None
    ) -> None:
        values: dict[str, Any] = {
            "status": status,
            "error": (error or None) and error[:500],
            "locked_at": None,
            "locked_by": None,
            "updated_at": func.now(),
        }
        if retry_in is not None:
            values["run_after"] = datetime.now(UTC) + timedelta(seconds=retry_in)
        async with self.db.session() as session:
            await session.execute(
                update(IngestionJob).where(IngestionJob.id == uuid.UUID(job_id)).values(**values)
            )

    # ------------------------------------------------------------------ status, deletion
    async def status(self, document_id: str) -> dict[str, Any]:
        try:
            did = uuid.UUID(document_id)
        except ValueError as exc:
            raise NotFound("document not found") from exc
        async with self.db.sessions() as session:
            doc = await session.get(Document, did)
            if doc is None:
                raise NotFound("document not found")
            job = await session.scalar(
                select(IngestionJob)
                .where(IngestionJob.document_id == did)
                .order_by(IngestionJob.created_at.desc())
                .limit(1)
            )
        return {
            "documentId": str(doc.id),
            "source": doc.source,
            "classification": doc.classification,
            "status": doc.status,
            "version": doc.current_version,
            "scanStatus": doc.scan_status,
            "piiKinds": list(doc.pii_kinds or []),
            "chunks": doc.chunk_count,
            "error": doc.error,
            "job": None
            if job is None
            else {
                "jobId": str(job.id),
                "status": job.status,
                "attempts": job.attempts,
                "error": job.error,
            },
        }

    async def storage_paths(self, document_id: str) -> list[str]:
        async with self.db.sessions() as session:
            rows = await session.scalars(
                select(DocumentVersion.storage_path).where(
                    DocumentVersion.document_id == uuid.UUID(document_id)
                )
            )
            return list(rows)

    async def delete(self, document_id: str) -> None:
        """Document, versions, chunks and jobs (cascade). Objects are deleted by the caller."""
        async with self.db.session() as session:
            await session.execute(delete(Document).where(Document.id == uuid.UUID(document_id)))
