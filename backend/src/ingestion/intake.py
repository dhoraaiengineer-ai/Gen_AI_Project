"""Document intake: validate → scan → store privately → record version → queue (ADR-046).

Runs inside an authenticated, authorized request (the presenter has already checked the
classification ABAC rule). Nothing is parsed or embedded here: that happens in the worker, so a
slow or hostile file cannot tie up the request. If recording fails after the object was stored,
the object is deleted again (no orphans). An object already at the planned path is replaced only
if no recorded version owns it (debris from a crashed attempt); if one does, a concurrent upload
won the race and this one gets a 409 instead of touching it.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from typing import Any

from src.core.errors import Conflict, ValidationFailed
from src.core.ports import ObjectStore
from src.data.repositories.documents import DocumentRepository, UploadPlan
from src.ingestion.scanning import MalwareScanner, scan_allows
from src.ingestion.validation import validate_upload
from src.providers.storage import ObjectExists
from src.rag.types import DocumentMeta

logger = logging.getLogger(__name__)


class DocumentIntake:
    def __init__(
        self,
        repo: DocumentRepository,
        store: ObjectStore,
        scanner: MalwareScanner,
        *,
        max_bytes: int,
        allow_unscanned: bool,
        embedding_model: str,
    ) -> None:
        self.repo, self.store, self.scanner = repo, store, scanner
        self.max_bytes, self.allow_unscanned = max_bytes, allow_unscanned
        self.embedding_model = embedding_model

    async def submit(
        self,
        raw_name: str,
        data: bytes,
        meta: DocumentMeta,
        *,
        uploaded_by: uuid.UUID | None,
        correlation_id: str | None,
    ) -> dict[str, Any]:
        file = validate_upload(raw_name, data, self.max_bytes)
        verdict = await self.scanner.scan(data)
        if verdict.status == "infected":
            raise ValidationFailed("the file was rejected by the malware scan")
        if not scan_allows(verdict, allow_unscanned=self.allow_unscanned):
            raise ValidationFailed("files cannot be accepted until they are malware-scanned")
        sha256 = hashlib.sha256(data).hexdigest()
        plan = await self.repo.plan_upload(file.name, sha256)
        if plan.unchanged:
            return {"source": file.name, "status": "unchanged", "documentId": str(plan.document_id),
                    "jobId": None, "version": plan.version}  # fmt: skip
        await self._put(plan, data, file.mime_type)
        try:
            job_id = await self.repo.record_upload(
                plan,
                source=file.name,
                meta=meta,
                sha256=sha256,
                size_bytes=file.size,
                mime_type=file.mime_type,
                scan_status=verdict.status,
                uploaded_by=uploaded_by,
                embedding_model=self.embedding_model,
                correlation_id=correlation_id,
            )
        except Exception:
            await self.store.delete([plan.storage_path])  # no orphaned object
            raise
        logger.info(
            "document queued",
            extra={"document_id": str(plan.document_id), "version": plan.version, "job_id": job_id},
        )
        return {"source": file.name, "status": "queued", "documentId": str(plan.document_id),
                "jobId": job_id, "version": plan.version}  # fmt: skip

    async def _put(self, plan: UploadPlan, data: bytes, mime: str) -> None:
        try:
            await self.store.put(plan.storage_path, data, mime)
        except ObjectExists:
            # A recorded version owns this object (a concurrent upload of the same file won the
            # race): never touch it. Otherwise it is debris from a crashed attempt: replace it.
            if await self.repo.version_exists(str(plan.document_id), plan.version):
                raise Conflict(
                    "another upload of this document is in progress; retry shortly"
                ) from None
            await self.store.delete([plan.storage_path])
            await self.store.put(plan.storage_path, data, mime)
