"""Durable ingestion worker (ADR-046, CLAUDE.md MT-8, capabilities 7 and 20).

For each claimed job, inside the job's own tenant scope (a job can never switch tenants):

1. **Re-authorize**: the tenant must still be active (checked at claim) and the uploader must
   still be an active member — a queued message is not permanent authorization.
2. Skip superseded versions; fetch the object and **verify its SHA-256** against the version.
3. Re-scan; reject infected files.
4. Extract text; **detect PII**. Personal data in a ``public`` document is rejected (it must be
   classified internal or higher); the kinds found are recorded on the document.
5. Chunk, embed (local model) and index; the document becomes ``ready``.

Transient failures (storage, database, embedding) retry with exponential backoff up to the job's
``max_attempts``; permanent ones (unreadable file, integrity, policy) fail at once. Every outcome
is recorded on the job and the document, and rejections are audited.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import socket
import uuid
from typing import Any

from src.core.errors import AppError, NotFound, ValidationFailed
from src.core.ports import ObjectStore
from src.core.tenancy import tenant_scope
from src.data.repositories.documents import ClaimedJob, DocumentRepository
from src.data.repositories.identity import IdentityRepository
from src.ingestion.scanning import MalwareScanner, scan_allows
from src.rag.ingestion import IngestionService
from src.security.audit import AuditEvent, AuditService
from src.security.pii import redact_text

logger = logging.getLogger(__name__)

BACKOFF_BASE_SECONDS = 5.0


class Rejected(Exception):
    """Permanent, policy-level refusal (no retry); the document becomes ``rejected``."""


class IngestionWorker:
    def __init__(
        self,
        documents: DocumentRepository,
        identities: IdentityRepository,
        store: ObjectStore,
        ingestion: IngestionService,
        scanner: MalwareScanner,
        *,
        allow_unscanned: bool,
        per_tenant: int = 2,
        poll_seconds: float = 2.0,
        audit: AuditService | None = None,
    ) -> None:
        self.documents, self.identities, self.store = documents, identities, store
        self.ingestion, self.scanner, self.audit = ingestion, scanner, audit
        self.allow_unscanned, self.per_tenant, self.poll_seconds = (
            allow_unscanned, per_tenant, poll_seconds,
        )  # fmt: skip
        self.worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"

    async def run_once(self) -> bool:
        """Process at most one job; False when the queue had nothing due."""
        job = await self.documents.claim_next_job(self.worker_id, self.per_tenant)
        if job is None:
            return False
        with tenant_scope(job.tenant_id):
            await self._process(job)
        return True

    async def drain(self, limit: int = 1000) -> int:
        processed = 0
        while processed < limit and await self.run_once():
            processed += 1
        return processed

    async def run_forever(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                busy = await self.run_once()
            except Exception:
                logger.exception("ingestion worker loop error")
                busy = False
            if not busy:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=self.poll_seconds)

    # ------------------------------------------------------------------ one job
    async def _process(self, job: ClaimedJob) -> None:
        try:
            outcome = await self._ingest(job)
        except Rejected as exc:
            await self._finish(job, document_status="rejected", job_status="failed", error=str(exc))
            await self._audit(job, "reject", str(exc))
            return
        except ValidationFailed as exc:  # unreadable/unsupported content: permanent
            await self._finish(
                job, document_status="failed", job_status="failed", error=exc.message
            )
            return
        except (AppError, OSError) as exc:  # storage/db/embeddings: transient
            await self._retry_or_fail(job, getattr(exc, "message", type(exc).__name__))
            return
        except Exception as exc:
            logger.exception("ingestion job crashed", extra={"job_id": job.job_id})
            await self._retry_or_fail(job, f"internal error ({type(exc).__name__})")
            return
        if outcome == "superseded":
            await self.documents.finish_job(job.job_id, status="cancelled",
                                            error="superseded by a newer version")  # fmt: skip
            return
        await self.documents.finish_job(job.job_id, status="succeeded")

    async def _ingest(self, job: ClaimedJob) -> str:
        if job.initiated_by is None or not await self.identities.active_membership(
            job.initiated_by, job.tenant_id
        ):
            raise Rejected("the uploader no longer has access to this tenant")
        try:
            source, meta, current = await self.documents.document_meta(job.document_id)
        except NotFound:
            return "superseded"  # document deleted meanwhile
        if job.version != current:
            return "superseded"
        record = await self.documents.version(job.document_id, job.version)
        data = await self.store.get(record.storage_path)
        if hashlib.sha256(data).hexdigest() != record.sha256 or len(data) != record.size_bytes:
            raise Rejected("integrity check failed: stored object differs from the upload")
        verdict = await self.scanner.scan(data)
        if verdict.status == "infected":
            raise Rejected("the file was rejected by the malware scan")
        if not scan_allows(verdict, allow_unscanned=self.allow_unscanned):
            raise Rejected("files cannot be processed until they are malware-scanned")
        await self.documents.set_document_state(job.document_id, status="processing")
        doc = self.ingestion.load(data, source)
        pii = sorted({kind for section in doc.sections for kind in redact_text(section.text)[1]})
        if pii and meta.classification == "public":
            await self.documents.set_document_state(  # keep what was found, for the record
                job.document_id, status="processing", pii_kinds=pii, scan_status=verdict.status
            )
            raise Rejected(
                f"personal data found ({', '.join(pii)}) in a public document: "
                "classify it internal or higher"
            )
        result = await self.ingestion.index_loaded(uuid.UUID(job.document_id), doc, meta)
        await self.documents.set_document_state(
            job.document_id, status=result.status, pii_kinds=pii, scan_status=verdict.status,
            error="; ".join(result.warnings)[:500] or None,
        )  # fmt: skip
        logger.info("document indexed", extra={"document_id": job.document_id,
                                               "chunks": result.chunks, "pii": pii})  # fmt: skip
        return "indexed"

    async def _retry_or_fail(self, job: ClaimedJob, error: str) -> None:
        if job.attempts < job.max_attempts:
            delay = BACKOFF_BASE_SECONDS * 2 ** (job.attempts - 1)
            await self.documents.finish_job(job.job_id, status="queued", error=error,
                                            retry_in=delay)  # fmt: skip
            return
        await self._finish(job, document_status="failed", job_status="failed", error=error)

    async def _finish(
        self, job: ClaimedJob, *, document_status: str, job_status: str, error: str
    ) -> None:
        with contextlib.suppress(NotFound):  # deleted meanwhile
            await self.documents.set_document_state(job.document_id, status=document_status,
                                                    error=error)  # fmt: skip
        await self.documents.finish_job(job.job_id, status=job_status, error=error)

    async def _audit(self, job: ClaimedJob, decision: str, reason: str) -> None:
        if self.audit is None:
            return
        details: dict[str, Any] = {"job_id": job.job_id, "version": job.version}
        await self.audit.record(
            AuditEvent(
                action="document.ingest",
                decision=decision,
                reason=reason[:500],
                resource=f"document:{job.document_id}",
                request_id=job.correlation_id,
                user_id=job.initiated_by,
                details=details,
            )
        )
