"""Intake (store → record → queue, compensation, race handling) and the worker's governance
(re-authorization, integrity, scan, PII, retries) with in-memory fakes (ADR-046, MT-8)."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import pytest

from src.core.errors import Conflict, ProviderUnavailable
from src.data.repositories.documents import ClaimedJob, UploadPlan, VersionRecord, object_path
from src.ingestion.intake import DocumentIntake
from src.ingestion.scanning import EICAR, SignatureScanner
from src.ingestion.worker import IngestionWorker
from src.providers.storage import ObjectExists
from src.rag.types import DocumentMeta, LoadedDocument, Section

TENANT = "0b6d0f0e-7a3c-4d7e-9a51-2f9c6d0e1a01"
USER = "00000000-0000-0000-0000-000000000001"
DOC = "11111111-2222-3333-4444-555555555555"
META = DocumentMeta(doc_type="internal", classification="internal")


class FakeStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []

    async def put(self, path: str, data: bytes, content_type: str) -> None:
        if path in self.objects:
            raise ObjectExists("exists")
        self.objects[path] = data

    async def get(self, path: str) -> bytes:
        return self.objects[path]

    async def delete(self, paths: list[str]) -> None:
        for p in paths:
            self.deleted.append(p)
            self.objects.pop(p, None)

    async def signed_url(self, path: str, expires_in: int) -> str:
        return f"http://storage/{path}"


@dataclass
class FakeDocs:
    plan: UploadPlan
    fail_record: bool = False
    recorded: list[dict[str, Any]] = field(default_factory=list)
    has_version: bool = False

    async def plan_upload(self, source: str, sha256: str) -> UploadPlan:
        return self.plan

    async def record_upload(self, plan: UploadPlan, **kwargs: Any) -> str:
        if self.fail_record:
            raise RuntimeError("db down")
        self.recorded.append(kwargs)
        return "job-1"

    async def version_exists(self, document_id: str, version: int) -> bool:
        return self.has_version


def _plan(unchanged: bool = False) -> UploadPlan:
    return UploadPlan(uuid.UUID(DOC), 1, object_path(TENANT, DOC, 1), unchanged)


def _intake(docs: FakeDocs, store: FakeStore) -> DocumentIntake:
    return DocumentIntake(
        docs,  # type: ignore[arg-type]
        store,
        SignatureScanner(),
        max_bytes=1024 * 1024,
        allow_unscanned=True,
        embedding_model="local:m",
    )


async def _submit(intake: DocumentIntake, data: bytes = b"Policy text") -> dict[str, Any]:
    return await intake.submit(
        "policy.md", data, META, uploaded_by=uuid.UUID(USER), correlation_id="req_1"
    )


# ---------------------------------------------------------------- intake


async def test_intake_stores_then_records_and_queues() -> None:
    docs, store = FakeDocs(_plan()), FakeStore()
    result = await _submit(_intake(docs, store))
    assert result["status"] == "queued" and result["jobId"] == "job-1"
    assert store.objects[_plan().storage_path] == b"Policy text"
    assert docs.recorded[0]["sha256"] == hashlib.sha256(b"Policy text").hexdigest()


async def test_unchanged_upload_stores_nothing() -> None:
    docs, store = FakeDocs(_plan(unchanged=True)), FakeStore()
    assert (await _submit(_intake(docs, store)))["status"] == "unchanged"
    assert store.objects == {} and docs.recorded == []


async def test_failed_recording_removes_the_stored_object() -> None:
    docs, store = FakeDocs(_plan(), fail_record=True), FakeStore()
    with pytest.raises(RuntimeError):
        await _submit(_intake(docs, store))
    assert store.objects == {} and store.deleted == [_plan().storage_path]


async def test_debris_from_a_crashed_attempt_is_replaced() -> None:
    docs, store = FakeDocs(_plan(), has_version=False), FakeStore()
    store.objects[_plan().storage_path] = b"stale bytes"
    await _submit(_intake(docs, store))
    assert store.objects[_plan().storage_path] == b"Policy text"


async def test_object_owned_by_a_recorded_version_is_never_touched() -> None:
    docs, store = FakeDocs(_plan(), has_version=True), FakeStore()
    store.objects[_plan().storage_path] = b"winner's bytes"
    with pytest.raises(Conflict):
        await _submit(_intake(docs, store))
    assert store.objects[_plan().storage_path] == b"winner's bytes"


async def test_infected_upload_is_rejected_before_storage() -> None:
    from src.core.errors import ValidationFailed  # noqa: PLC0415

    docs, store = FakeDocs(_plan()), FakeStore()
    with pytest.raises(ValidationFailed, match="malware"):
        await _submit(_intake(docs, store), b"x" + EICAR)
    assert store.objects == {}


# ---------------------------------------------------------------- worker


class WorkerDocs:
    def __init__(self, data: bytes, *, current: int = 1, classification: str = "internal") -> None:
        self.data, self.current, self.classification = data, current, classification
        self.states: list[dict[str, Any]] = []
        self.finished: list[dict[str, Any]] = []
        self.jobs = [self._job()]

    def _job(self, attempts: int = 1) -> ClaimedJob:
        return ClaimedJob("job-1", TENANT, DOC, 1, USER, attempts, 3, "req_1")

    async def claim_next_job(self, worker: str, per_tenant: int) -> ClaimedJob | None:
        return self.jobs.pop(0) if self.jobs else None

    async def document_meta(self, document_id: str) -> tuple[str, DocumentMeta, int]:
        return (
            "policy.md",
            DocumentMeta(doc_type="internal", classification=self.classification),
            self.current,
        )

    async def version(self, document_id: str, version: int) -> VersionRecord:
        return VersionRecord(
            object_path(TENANT, DOC, 1),
            hashlib.sha256(self.data).hexdigest(),
            "text/markdown",
            len(self.data),
        )

    async def set_document_state(self, document_id: str, **kwargs: Any) -> None:
        self.states.append(kwargs)

    async def finish_job(self, job_id: str, **kwargs: Any) -> None:
        self.finished.append(kwargs)


class Identities:
    def __init__(self, member: bool = True) -> None:
        self.member = member

    async def active_membership(self, user_id: str, tenant_id: str) -> object | None:
        return object() if self.member else None


class FakeIngestion:
    def __init__(self, fail: Exception | None = None) -> None:
        self.fail, self.indexed = fail, 0

    def load(self, data: bytes, name: str) -> LoadedDocument:
        return LoadedDocument(name, "md", name, [Section(data.decode())])

    async def index_loaded(self, document_id: uuid.UUID, doc: LoadedDocument, meta: Any) -> Any:
        if self.fail:
            raise self.fail
        self.indexed += 1
        return SimpleNamespace(status="ready", chunks=1, warnings=())


def _worker(
    docs: WorkerDocs,
    *,
    stored: bytes | None = None,
    member: bool = True,
    ingestion: FakeIngestion | None = None,
) -> tuple[IngestionWorker, FakeIngestion]:
    store = FakeStore()
    store.objects[object_path(TENANT, DOC, 1)] = docs.data if stored is None else stored
    ing = ingestion or FakeIngestion()
    worker = IngestionWorker(
        docs,  # type: ignore[arg-type]
        Identities(member),  # type: ignore[arg-type]
        store,
        ing,  # type: ignore[arg-type]
        SignatureScanner(),
        allow_unscanned=True,
    )
    return worker, ing


async def test_job_is_indexed_in_its_own_tenant_scope() -> None:
    docs = WorkerDocs(b"Ordinary policy text")
    worker, ing = _worker(docs)
    assert await worker.run_once() is True
    assert ing.indexed == 1 and docs.finished[-1]["status"] == "succeeded"
    assert docs.states[-1]["status"] == "ready"
    assert await worker.run_once() is False  # queue empty


async def test_uploader_without_access_is_rejected_before_any_work() -> None:
    docs = WorkerDocs(b"text")
    worker, ing = _worker(docs, member=False)
    await worker.run_once()
    assert ing.indexed == 0 and docs.states[-1]["status"] == "rejected"
    assert "no longer has access" in docs.states[-1]["error"]


async def test_superseded_version_is_cancelled() -> None:
    docs = WorkerDocs(b"text", current=2)
    worker, ing = _worker(docs)
    await worker.run_once()
    assert ing.indexed == 0 and docs.finished[-1]["status"] == "cancelled"


async def test_tampered_object_fails_the_integrity_check() -> None:
    docs = WorkerDocs(b"original bytes")
    worker, ing = _worker(docs, stored=b"swapped bytes!")
    await worker.run_once()
    assert ing.indexed == 0 and "integrity" in docs.states[-1]["error"]


async def test_pii_in_a_public_document_is_rejected_and_recorded() -> None:
    docs = WorkerDocs(b"Call jane.doe@example.com", classification="public")
    worker, ing = _worker(docs)
    await worker.run_once()
    assert ing.indexed == 0 and docs.states[-1]["status"] == "rejected"
    assert any("email" in (s.get("pii_kinds") or []) for s in docs.states)


async def test_pii_in_an_internal_document_is_indexed_with_its_kinds() -> None:
    docs = WorkerDocs(b"Call jane.doe@example.com")
    worker, ing = _worker(docs)
    await worker.run_once()
    assert ing.indexed == 1 and docs.states[-1]["pii_kinds"] == ["email"]


async def test_transient_failure_retries_with_backoff() -> None:
    docs = WorkerDocs(b"text")
    worker, _ = _worker(docs, ingestion=FakeIngestion(ProviderUnavailable("embeddings down")))
    await worker.run_once()
    assert docs.finished[-1]["status"] == "queued" and docs.finished[-1]["retry_in"] > 0


async def test_last_attempt_fails_for_good() -> None:
    docs = WorkerDocs(b"text")
    docs.jobs = [docs._job(attempts=3)]
    worker, _ = _worker(docs, ingestion=FakeIngestion(ProviderUnavailable("embeddings down")))
    await worker.run_once()
    assert docs.finished[-1]["status"] == "failed" and docs.states[-1]["status"] == "failed"
